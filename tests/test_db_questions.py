"""Questions against the development database (marker db; the owner runs these).

Covers the SQL behind tests/questions/test_store.py: each client_message_id case, the caps at
their edge, simultaneous claims and retries from several connections (one winner, through the
advisory lock), the fence, an answer always after its question, cross-user access, a guest's
demo conversation and the one-transaction finish.

Single-connection tests run in one transaction that is rolled back. The simultaneous tests
need committed rows visible to several connections: they create their own marked users and
remove them at the end with tests/db_cleanup.py, which first takes those users' own questions
out of ops.daily_question_totals (every other row cascades from auth.users), so the real
totals are left as they were.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from app.db import Database
from app.db.repositories.analysis_runs import (
    NO_TOOL,
    NewAnalysisRun,
    RunTelemetry,
    insert_analysis_run,
)
from app.db.repositories.conversations import create_conversation, get_owned_conversation
from app.db.repositories.messages import (
    CountedClaim,
    NewAnswer,
    NewQuestion,
    QuestionCaps,
    claim_question,
    complete_question,
    fail_question,
    find_question,
    get_saved_answer,
    insert_answer,
    insert_question,
    lock_questions,
    recent_turns,
    reclaim_question,
)
from app.db.repositories.usage import daily_question_totals
from app.errors import AppError, DailyLimitError, GlobalLimitError, QuestionInProgressError
from app.questions.slots import SlotPool
from app.questions.store import DbQuestionStore, QuestionRequest
from app.usage import record_question, utc_today
from tests.conftest import make_settings
from tests.db_cleanup import counted_today, new_marked_user, remove_test_users
from tests.test_db_datasets import TEST_DATABASE_URL, make_demo, new_user, register, savepoint
from tests.test_db_datasets import conn as conn  # noqa: F401 - fixture

pytestmark = pytest.mark.db

LEASE_S = 130.0


def telemetry() -> RunTelemetry:
    return RunTelemetry(
        model="claude-opus-5-5",
        effort="medium",
        prompt_version="v4",
        input_tokens=1200,
        output_tokens=300,
        llm_ms=900,
        validation_retries=1,
        grounding_passed=True,
        explanation_source="ai",
    )


def setup(conn: psycopg.Connection, *, demo: bool = False) -> tuple[uuid.UUID, Any, uuid.UUID]:
    owner = new_user(conn)
    new = register(conn, owner)
    if demo:
        make_demo(conn, new)
    asker = new_user(conn, anonymous=demo) if demo else owner
    conversation_id = create_conversation(
        conn, user_id=asker, dataset_id=new.dataset_id, is_guest=demo
    )
    assert conversation_id is not None
    return asker, new, conversation_id


def run(new: Any, conversation_id: uuid.UUID, tool: str = "aggregate_metric") -> NewAnalysisRun:
    return NewAnalysisRun(
        version_id=new.version_id,
        tool_name=tool,
        parameters={},
        status="success" if tool != NO_TOOL else "failed",
        conversation_id=conversation_id,
        telemetry=telemetry(),
    )


# ----- single connection -----


def test_question_lifecycle_saves_run_answer_and_order(conn: psycopg.Connection) -> None:
    user, new, cid = setup(conn)
    lock_questions(conn, user_id=user, wait_s=2)
    cmid = uuid.uuid4()
    claim = insert_question(
        conn, user_id=user, conversation_id=cid, client_message_id=cmid, content="Sales?"
    )
    assert claim is not None
    saved = find_question(
        conn, user_id=user, conversation_id=cid, client_message_id=cmid, lease_s=LEASE_S
    )
    assert saved is not None and saved.status == "pending" and not saved.abandoned
    run_id = insert_analysis_run(conn, user_id=user, run=run(new, cid))
    assert run_id is not None
    assert complete_question(conn, user_id=user, claim=claim, analysis_run_id=run_id)
    answer_id = insert_answer(
        conn,
        user_id=user,
        claim=claim,
        answer=NewAnswer(uuid.uuid4(), cid, run_id, "Sales were $10.", {"schema_version": 1}),
    )
    assert answer_id is not None
    assert get_saved_answer(conn, user_id=user, analysis_run_id=run_id) == {"schema_version": 1}
    row = conn.execute(
        "select model, prompt_version, input_tokens, validation_retries, grounding_passed,"
        " explanation_source from public.analysis_runs where id = %s",
        (run_id,),
    ).fetchone()
    assert row == ("claude-opus-5-5", "v4", 1200, 1, True, "ai")
    q, a = conn.execute(
        "select created_at from public.messages where conversation_id = %s order by created_at",
        (cid,),
    ).fetchall()
    assert q[0] < a[0]
    turns = recent_turns(conn, user_id=user, conversation_id=cid, turns=6)
    assert [t.role for t in turns] == ["user", "assistant"]


def test_the_answer_follows_a_rerun_question_even_with_now_earlier(
    conn: psycopg.Connection,
) -> None:
    user, new, cid = setup(conn)
    claim = insert_question(
        conn, user_id=user, conversation_id=cid, client_message_id=uuid.uuid4(), content="q?"
    )
    assert claim is not None and fail_question(conn, user_id=user, claim=claim)
    # In one transaction now() stays at its start, so a re-run's clock_timestamp() is later
    # than now(): the answer must still come after the question.
    again = reclaim_question(conn, user_id=user, message_id=claim.message_id)
    assert again is not None and again.claimed_at > claim.claimed_at
    run_id = insert_analysis_run(conn, user_id=user, run=run(new, cid))
    assert run_id is not None
    assert complete_question(conn, user_id=user, claim=again, analysis_run_id=run_id)
    insert_answer(
        conn,
        user_id=user,
        claim=again,
        answer=NewAnswer(uuid.uuid4(), cid, run_id, "a", {"schema_version": 1}),
    )
    rows = conn.execute(
        "select role, created_at from public.messages where conversation_id = %s"
        " order by created_at",
        (cid,),
    ).fetchall()
    assert [r[0] for r in rows] == ["user", "assistant"]


def test_the_fence_refuses_a_stale_claim(conn: psycopg.Connection) -> None:
    user, new, cid = setup(conn)
    claim = insert_question(
        conn, user_id=user, conversation_id=cid, client_message_id=uuid.uuid4(), content="q?"
    )
    assert claim is not None
    fail_question(conn, user_id=user, claim=claim)
    again = reclaim_question(conn, user_id=user, message_id=claim.message_id)
    assert again is not None
    run_id = insert_analysis_run(conn, user_id=user, run=run(new, cid))
    assert run_id is not None
    assert not complete_question(conn, user_id=user, claim=claim, analysis_run_id=run_id)
    assert not fail_question(conn, user_id=user, claim=claim)
    assert complete_question(conn, user_id=user, claim=again, analysis_run_id=run_id)
    assert reclaim_question(conn, user_id=user, message_id=claim.message_id) is None  # complete


def test_the_lease_is_measured_on_the_database_clock(conn: psycopg.Connection) -> None:
    user, _, cid = setup(conn)
    cmid = uuid.uuid4()
    claim = insert_question(
        conn, user_id=user, conversation_id=cid, client_message_id=cmid, content="q?"
    )
    assert claim is not None
    conn.execute(
        "update public.messages set created_at = created_at - interval '131 seconds' where id = %s",
        (claim.message_id,),
    )
    saved = find_question(
        conn, user_id=user, conversation_id=cid, client_message_id=cmid, lease_s=LEASE_S
    )
    assert saved is not None and saved.abandoned


def test_another_users_conversation_messages_and_runs_are_invisible(
    conn: psycopg.Connection,
) -> None:
    user, new, cid = setup(conn)
    intruder = new_user(conn)
    cmid = uuid.uuid4()
    claim = insert_question(
        conn, user_id=user, conversation_id=cid, client_message_id=cmid, content="q?"
    )
    assert claim is not None
    run_id = insert_analysis_run(conn, user_id=user, run=run(new, cid))
    assert run_id is not None
    complete_question(conn, user_id=user, claim=claim, analysis_run_id=run_id)
    insert_answer(
        conn,
        user_id=user,
        claim=claim,
        answer=NewAnswer(uuid.uuid4(), cid, run_id, "a", {"schema_version": 1}),
    )
    assert get_owned_conversation(conn, user_id=intruder, conversation_id=cid) is None
    assert (
        find_question(
            conn, user_id=intruder, conversation_id=cid, client_message_id=cmid, lease_s=LEASE_S
        )
        is None
    )
    assert get_saved_answer(conn, user_id=intruder, analysis_run_id=run_id) is None
    assert recent_turns(conn, user_id=intruder, conversation_id=cid, turns=6) == []
    assert (
        insert_question(
            conn,
            user_id=intruder,
            conversation_id=cid,
            client_message_id=uuid.uuid4(),
            content="mine?",
        )
        is None
    )
    assert reclaim_question(conn, user_id=intruder, message_id=claim.message_id) is None
    assert not fail_question(conn, user_id=intruder, claim=claim)
    assert (
        insert_answer(
            conn,
            user_id=intruder,
            claim=claim,
            answer=NewAnswer(uuid.uuid4(), cid, run_id, "x", {}),
        )
        is None
    )
    with savepoint(conn):  # a run in someone else's conversation is refused
        assert insert_analysis_run(conn, user_id=intruder, run=run(new, cid)) is None


def _usage_rows(conn: psycopg.Connection, *users: uuid.UUID) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select user_id, questions from public.usage_counters where user_id = any(%s)",
        (list(users),),
    ).fetchall()


def test_the_claim_statement_never_claims_or_counts_for_another_user(
    conn: psycopg.Connection,
) -> None:
    # The live claim SQL (security review of the one-statement claim, L1): the store would
    # 404 before it, so the statement's own user_id filters are checked here.
    user, _new, cid = setup(conn)
    intruder = new_user(conn)
    caps = QuestionCaps(user=30, total=10**6)
    mine = claim_question(
        conn,
        user_id=user,
        question=NewQuestion(cid, uuid.uuid4(), "q?"),
        reclaim=None,
        caps=caps,
    )
    assert mine.claim is not None
    assert fail_question(conn, user_id=user, claim=mine.claim)
    before = _usage_rows(conn, user, intruder)
    stolen = claim_question(  # a new question in the victim's conversation
        conn,
        user_id=intruder,
        question=NewQuestion(cid, uuid.uuid4(), "mine?"),
        reclaim=None,
        caps=caps,
    )
    rerun = claim_question(  # a re-run of the victim's failed question
        conn,
        user_id=intruder,
        question=NewQuestion(cid, uuid.uuid4(), "q?"),
        reclaim=mine.claim.message_id,
        caps=caps,
    )
    assert stolen == CountedClaim(None) and rerun == CountedClaim(None)
    row = conn.execute(
        "select status, created_at from public.messages where id = %s", (mine.claim.message_id,)
    ).fetchone()
    assert row == ("failed", mine.claim.claimed_at)
    count = conn.execute(
        "select count(*) from public.messages where conversation_id = %s", (cid,)
    ).fetchone()
    assert count == (1,)
    assert _usage_rows(conn, user, intruder) == before  # the intruder has no row at all
    assert all(u != intruder for u, _ in before)


def test_the_claim_statement_refused_at_the_global_cap_writes_nothing(
    conn: psycopg.Connection,
) -> None:
    user, _new, cid = setup(conn)
    total, _guests = counted_today(conn)
    refused = claim_question(
        conn,
        user_id=user,
        question=NewQuestion(cid, uuid.uuid4(), "q?"),
        reclaim=None,
        caps=QuestionCaps(user=30, total=total),
    )
    assert refused == CountedClaim(None, "global")
    count = conn.execute(
        "select count(*) from public.messages where conversation_id = %s", (cid,)
    ).fetchone()
    assert count == (0,) and _usage_rows(conn, user) == []


def _guest_total(conn: psycopg.Connection) -> int:
    """The guests' count the claim compares with their share today (stored or live, greater)."""
    return counted_today(conn)[1]


def test_the_claim_statement_holds_guests_to_their_share(conn: psycopg.Connection) -> None:
    """Security review step 7.4 (B-M2): guests together stop at their share of the global cap,
    counted from auth.users.is_anonymous; registered users are not held to it."""
    guest, _new, cid = setup(conn, demo=True)
    total, _guests = counted_today(conn)
    share = _guest_total(conn)
    refused = claim_question(
        conn,
        user_id=guest,
        question=NewQuestion(cid, uuid.uuid4(), "q?"),
        reclaim=None,
        caps=QuestionCaps(user=15, total=total + 10, guests=share),
    )
    assert refused == CountedClaim(None, "global") and _usage_rows(conn, guest) == []
    claimed = claim_question(
        conn,
        user_id=guest,
        question=NewQuestion(cid, uuid.uuid4(), "q?"),
        reclaim=None,
        caps=QuestionCaps(user=15, total=total + 10, guests=share + 1),
    )
    assert claimed.claim is not None and _guest_total(conn) == share + 1
    owner, _new2, owner_cid = setup(conn)
    registered = claim_question(
        conn,
        user_id=owner,
        question=NewQuestion(owner_cid, uuid.uuid4(), "q?"),
        reclaim=None,
        caps=QuestionCaps(user=30, total=total + 10, guests=None),
    )
    assert registered.claim is not None


def test_a_guest_asks_about_the_demo_in_their_own_conversation(conn: psycopg.Connection) -> None:
    guest, new, cid = setup(conn, demo=True)
    claim = insert_question(
        conn, user_id=guest, conversation_id=cid, client_message_id=uuid.uuid4(), content="q?"
    )
    assert claim is not None
    run_id = insert_analysis_run(conn, user_id=guest, run=run(new, cid))
    assert run_id is not None
    assert complete_question(conn, user_id=guest, claim=claim, analysis_run_id=run_id)


def test_a_failure_before_a_tool_is_recorded_as_no_tool(conn: psycopg.Connection) -> None:
    user, new, cid = setup(conn)
    run_id = insert_analysis_run(conn, user_id=user, run=run(new, cid, tool=NO_TOOL))
    assert run_id is not None
    row = conn.execute(
        "select tool_name, status from public.analysis_runs where id = %s", (run_id,)
    ).fetchone()
    assert row == (NO_TOOL, "failed")


def test_the_global_total_counts_every_user(conn: psycopg.Connection) -> None:
    today = utc_today()
    before = daily_question_totals(conn, usage_date=today)
    record_question(conn, user_id=new_user(conn))
    record_question(conn, user_id=new_user(conn, anonymous=True))
    after = daily_question_totals(conn, usage_date=today)
    assert after.questions == before.questions + 2
    assert after.guest_questions == before.guest_questions + 1


# ----- several connections (committed rows, removed at the end) -----


@pytest.fixture
def committed() -> Iterator[dict[str, Any]]:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    users: list[uuid.UUID] = []
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as c:
        user = new_marked_user(c)
        users.append(user)
        new = register(c, user)
        cid = create_conversation(c, user_id=user, dataset_id=new.dataset_id, is_guest=False)
        c.commit()
    settings = make_settings(database_url=TEST_DATABASE_URL)
    database = Database(settings)
    try:
        yield {
            "user": user,
            "new": new,
            "cid": cid,
            "database": database,
            "settings": settings,
            "users": users,
        }
    finally:
        database.close()
        with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as c:
            remove_test_users(c, users)


def _together(count: int, action: Any) -> list[Any]:
    results: list[Any] = [None] * count
    barrier = threading.Barrier(count)

    def go(i: int) -> None:
        barrier.wait()
        try:
            results[i] = action(i)
        except AppError as exc:
            results[i] = exc

    threads = [threading.Thread(target=go, args=(i,)) for i in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results


def _request(w: dict[str, Any], content: str = "q?", **kw: Any) -> QuestionRequest:
    return QuestionRequest(
        user_id=w["user"],
        is_guest=False,
        conversation_id=w["cid"],
        client_message_id=kw.pop("cmid", uuid.uuid4()),
        content=content,
    )


def test_simultaneous_claims_of_one_id_start_one_run(committed: dict[str, Any]) -> None:
    store = DbQuestionStore(committed["database"], committed["settings"])
    slots = SlotPool(16)
    req = _request(committed)
    results = _together(4, lambda _: store.claim(req, slots))
    winners = [r for r in results if not isinstance(r, AppError)]
    assert len(winners) == 1
    assert all(isinstance(r, QuestionInProgressError) for r in results if r not in winners)


def test_simultaneous_retries_of_a_failed_question_start_one_run(
    committed: dict[str, Any],
) -> None:
    store = DbQuestionStore(committed["database"], committed["settings"])
    slots = SlotPool(16)
    req = _request(committed)
    first = store.claim(req, slots)
    assert first.claim is not None and store.fail(req, first.claim, None, refund=False)
    results = _together(4, lambda _: store.claim(req, slots))
    assert sum(not isinstance(r, AppError) for r in results) == 1


def test_simultaneous_questions_stop_exactly_at_the_user_cap(committed: dict[str, Any]) -> None:
    settings = committed["settings"].model_copy(update={"daily_questions_registered": 2})
    store = DbQuestionStore(committed["database"], settings)
    slots = SlotPool(16)
    results = _together(4, lambda i: store.claim(_request(committed, f"q{i}?"), slots))
    assert sum(not isinstance(r, AppError) for r in results) == 2
    assert sum(isinstance(r, DailyLimitError) for r in results) == 2


def test_the_global_cap_refuses_at_its_edge(committed: dict[str, Any]) -> None:
    with committed["database"].connection() as c:
        total, _guests = counted_today(c)
    settings = committed["settings"].model_copy(update={"global_daily_questions": total + 1})
    store = DbQuestionStore(committed["database"], settings)
    slots = SlotPool(16)
    assert store.claim(_request(committed, "a?"), slots).kind == "run"
    with pytest.raises(GlobalLimitError):
        store.claim(_request(committed, "b?"), slots)


def test_finish_is_one_transaction(committed: dict[str, Any]) -> None:
    store = DbQuestionStore(committed["database"], committed["settings"])
    slots = SlotPool(16)
    req = _request(committed)
    result = store.claim(req, slots)
    assert result.claim is not None

    def broken(run_id: uuid.UUID, answer_id: uuid.UUID) -> tuple[str, dict[str, Any]]:
        return "a", {"bad": float("nan")}  # jsonb refuses NaN: the insert fails

    with pytest.raises(ValueError, match="Out of range float values"):
        store.finish(req, result.claim, run(committed["new"], committed["cid"]), broken)
    with committed["database"].connection() as c:
        runs = c.execute(
            "select count(*) from public.analysis_runs where conversation_id = %s",
            (committed["cid"],),
        ).fetchone()
        status = c.execute(
            "select status from public.messages where id = %s", (result.claim.message_id,)
        ).fetchone()
    assert runs == (0,) and status == ("pending",)


def test_a_guest_starts_conversations_on_demo_datasets_only(conn: psycopg.Connection) -> None:
    guest = new_user(conn, anonymous=True)
    own = register(conn, guest)  # not possible through the API; the SQL must refuse it anyway
    assert (
        create_conversation(conn, user_id=guest, dataset_id=own.dataset_id, is_guest=True) is None
    )
    owner = new_user(conn)
    demo = register(conn, owner)
    make_demo(conn, demo)
    assert create_conversation(conn, user_id=guest, dataset_id=demo.dataset_id, is_guest=True)


def test_the_question_locks_give_up_after_their_wait(committed: dict[str, Any]) -> None:
    """A claim waits at most LOCK_WAIT_S for another claim's locks, then 503."""
    from app.errors import ServiceUnavailableError

    store = DbQuestionStore(committed["database"], committed["settings"])
    slots = SlotPool(16)
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as holder:
        lock_questions(holder, user_id=committed["user"], wait_s=5)  # another claim holds them
        with pytest.raises(ServiceUnavailableError) as caught:
            store.claim(_request(committed), slots)
        holder.rollback()
    assert caught.value.retry_after == 5 and slots.in_use == 0


# ----- daily questions given back after service failures (TD-066) -----
# The refund flag comes from the same decision the orchestrator uses (refundable), with the
# error each live failure path raises.


def _used(w: dict[str, Any], day: Any = None) -> int:
    from app.db.repositories.usage import get_usage_for_day

    with w["database"].connection() as c:
        return get_usage_for_day(c, user_id=w["user"], usage_date=day or utc_today()).questions


def _answer(store: DbQuestionStore, w: dict[str, Any], req: QuestionRequest) -> None:
    from app.schemas.conversations import Clarification, QuestionResponse

    result = store.claim(req, SlotPool(16))
    assert result.claim is not None

    def build(run_id: uuid.UUID, answer_id: uuid.UUID) -> tuple[str, dict[str, Any]]:
        response = QuestionResponse(
            kind="clarification",
            conversation_id=w["cid"],
            user_message_id=result.claim.message_id,  # type: ignore[union-attr]
            message_id=answer_id,
            analysis_run_id=run_id,
            clarification=Clarification(question="Which period?"),
        )
        return "Which period?", response.model_dump(mode="json")

    assert store.finish(req, result.claim, run(w["new"], w["cid"]), build) is not None


def _fails(store: DbQuestionStore, req: QuestionRequest, error: AppError, *, billed: bool) -> Any:
    """Claim and fail one question the way the orchestrator records it; its claim."""
    from app.questions.store import refundable

    result = store.claim(req, SlotPool(16))
    assert result.claim is not None
    assert store.fail(req, result.claim, None, refund=refundable(error, billed=billed))
    return result.claim


def test_an_unbilled_failure_is_given_back_and_its_retry_counts_once(
    committed: dict[str, Any],
) -> None:
    from app.errors import LlmUnavailableError

    store = DbQuestionStore(committed["database"], committed["settings"])
    req = _request(committed)
    before = _used(committed)
    _fails(store, req, LlmUnavailableError(), billed=False)
    assert _used(committed) == before
    _answer(store, committed, req)  # the retry, same client_message_id
    assert _used(committed) == before + 1


def test_busy_then_the_automatic_retry_uses_one_question(committed: dict[str, Any]) -> None:
    from app.errors import LlmBusyError

    store = DbQuestionStore(committed["database"], committed["settings"])
    req = _request(committed)
    before = _used(committed)
    _fails(store, req, LlmBusyError(), billed=False)  # busy on the first call
    _answer(store, committed, req)
    assert _used(committed) == before + 1


def test_a_billed_failure_keeps_its_count_and_its_retry_counts_again(
    committed: dict[str, Any],
) -> None:
    from app.errors import LlmBusyError

    store = DbQuestionStore(committed["database"], committed["settings"])
    req = _request(committed)
    before = _used(committed)
    _fails(store, req, LlmBusyError(), billed=True)
    assert _used(committed) == before + 1
    _answer(store, committed, req)
    assert _used(committed) == before + 2  # the accepted edge, TD-073


def test_not_found_while_running_keeps_its_count(committed: dict[str, Any]) -> None:
    from app.errors import NotFoundError

    store = DbQuestionStore(committed["database"], committed["settings"])
    before = _used(committed)
    _fails(store, _request(committed), NotFoundError(), billed=False)
    assert _used(committed) == before + 1


def test_a_refund_happens_at_most_once(committed: dict[str, Any]) -> None:
    store = DbQuestionStore(committed["database"], committed["settings"])
    req = _request(committed)
    before = _used(committed)
    claim = _fails(store, req, AppError(), billed=False)
    assert not store.fail(req, claim, None, refund=True)  # fenced: already failed
    assert _used(committed) == before


def test_a_lost_claim_gives_nothing_back(committed: dict[str, Any]) -> None:
    store = DbQuestionStore(committed["database"], committed["settings"])
    slots = SlotPool(16)
    req = _request(committed)
    before = _used(committed)
    first = store.claim(req, slots)
    assert first.claim is not None
    assert store.fail(req, first.claim, None, refund=False)  # e.g. the shutdown hook
    assert store.claim(req, slots).kind == "run"  # a retry takes it over, counted
    assert not store.fail(req, first.claim, None, refund=True)  # the old run
    assert _used(committed) == before + 2


def test_questions_failed_at_shutdown_keep_their_count(committed: dict[str, Any]) -> None:
    store = DbQuestionStore(committed["database"], committed["settings"])
    req = _request(committed)
    before = _used(committed)
    result = store.claim(req, SlotPool(16))
    assert result.claim is not None
    assert store.fail_claims([(req, result.claim)]) == 1
    assert _used(committed) == before + 1


def test_a_question_is_counted_and_given_back_on_its_claim_day(
    committed: dict[str, Any],
) -> None:
    """A claim from before midnight UTC is refunded to that day, not to today."""
    from datetime import timedelta

    from app.db.repositories.messages import Claim
    from app.usage import utc_day

    store = DbQuestionStore(committed["database"], committed["settings"])
    req = _request(committed)
    result = store.claim(req, SlotPool(16))
    assert result.claim is not None
    assert utc_day(result.claim.claimed_at) == utc_today()
    yesterday = utc_today() - timedelta(days=1)
    with committed["database"].connection() as c:
        moved = c.execute(
            "update public.messages set created_at = created_at - interval '1 day'"
            " where id = %s returning created_at",
            (result.claim.message_id,),
        ).fetchone()
        assert moved is not None
        record_question(c, user_id=committed["user"], day=yesterday)  # as counted then
    today_before = _used(committed)
    claim = Claim(message_id=result.claim.message_id, claimed_at=moved[0])
    assert store.fail(req, claim, None, refund=True)
    assert _used(committed, yesterday) == 0
    assert _used(committed) == today_before


def test_a_refund_never_goes_below_zero(conn: psycopg.Connection) -> None:
    from app.db.repositories.usage import get_usage_for_day, refund_question

    user = new_user(conn)
    day = utc_today()
    assert not refund_question(conn, user_id=user, usage_date=day)  # no row
    record_question(conn, user_id=user, day=day)
    assert refund_question(conn, user_id=user, usage_date=day)
    assert not refund_question(conn, user_id=user, usage_date=day)
    assert get_usage_for_day(conn, user_id=user, usage_date=day).questions == 0


def test_a_refund_frees_exactly_one_place_under_the_global_cap(
    committed: dict[str, Any],
) -> None:
    with committed["database"].connection() as c:
        total, _guests = counted_today(c)
    settings = committed["settings"].model_copy(update={"global_daily_questions": total + 1})
    store = DbQuestionStore(committed["database"], settings)
    slots = SlotPool(16)
    req = _request(committed, "a?")
    running = store.claim(req, slots)
    assert running.claim is not None
    with pytest.raises(GlobalLimitError):
        store.claim(_request(committed, "b?"), slots)
    assert store.fail(req, running.claim, None, refund=True)
    assert store.claim(_request(committed, "c?"), slots).kind == "run"
    with pytest.raises(GlobalLimitError):
        store.claim(_request(committed, "d?"), slots)


def test_a_refund_never_touches_another_users_counter(conn: psycopg.Connection) -> None:
    from app.db.repositories.usage import get_usage_for_day, refund_question

    a, b = new_user(conn), new_user(conn)
    day = utc_today()
    record_question(conn, user_id=a, day=day)
    record_question(conn, user_id=b, day=day)
    assert refund_question(conn, user_id=a, usage_date=day)
    assert get_usage_for_day(conn, user_id=a, usage_date=day).questions == 0
    assert get_usage_for_day(conn, user_id=b, usage_date=day).questions == 1


def test_a_refused_cap_leaves_no_question_and_no_count(committed: dict[str, Any]) -> None:
    settings = committed["settings"].model_copy(update={"daily_questions_registered": 2})
    store = DbQuestionStore(committed["database"], settings)
    slots = SlotPool(16)
    requests = [_request(committed, f"q{i}?") for i in range(4)]
    results = _together(4, lambda i: store.claim(requests[i], slots))
    refused = [r for r, out in zip(requests, results, strict=True) if isinstance(out, AppError)]
    assert len(refused) == 2
    with committed["database"].connection() as c:
        for req in refused:
            row = c.execute(
                "select count(*) from public.messages"
                " where conversation_id = %s and client_message_id = %s",
                (committed["cid"], req.client_message_id),
            ).fetchone()
            assert row == (0,)
    assert _used(committed) == 2


def test_a_refund_racing_claims_at_the_user_cap_never_passes_it(
    committed: dict[str, Any],
) -> None:
    settings = committed["settings"].model_copy(update={"daily_questions_registered": 2})
    store = DbQuestionStore(committed["database"], settings)
    slots = SlotPool(16)
    held = [_request(committed, f"held{i}?") for i in range(2)]
    claims = [store.claim(req, slots).claim for req in held]  # at the cap, both running
    newcomers = [_request(committed, f"new{i}?") for i in range(3)]

    def act(i: int) -> Any:
        if i == 0:
            return store.fail(held[0], claims[0], None, refund=True)
        return store.claim(newcomers[i - 1], slots)

    results = _together(4, act)
    assert results[0] is True
    started = [r for r in results[1:] if not isinstance(r, AppError)]
    assert len(started) <= 1  # only the place the refund freed
    assert all(isinstance(r, DailyLimitError) for r in results[1:] if r not in started)
    assert _used(committed) <= 2
