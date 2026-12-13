"""Questions against the development database (marker db; the owner runs these).

Covers the SQL behind tests/questions/test_store.py: each client_message_id case, the caps at
their edge, simultaneous claims and retries from several connections (one winner, through the
advisory lock), the fence, an answer always after its question, cross-user access, a guest's
demo conversation and the one-transaction finish.

Single-connection tests run in one transaction that is rolled back. The simultaneous tests
need committed rows visible to several connections: they create their own users and remove
them at the end (every row cascades from auth.users).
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
    NewAnswer,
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
from app.db.repositories.usage import total_questions_for_day
from app.errors import AppError, DailyLimitError, GlobalLimitError, QuestionInProgressError
from app.questions.slots import SlotPool
from app.questions.store import DbQuestionStore, QuestionRequest
from app.usage import record_question, utc_today
from tests.conftest import make_settings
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
    before = total_questions_for_day(conn, usage_date=today)
    for _ in range(2):
        record_question(conn, user_id=new_user(conn))
    assert total_questions_for_day(conn, usage_date=today) == before + 2


# ----- several connections (committed rows, removed at the end) -----


@pytest.fixture
def committed() -> Iterator[dict[str, Any]]:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    users: list[uuid.UUID] = []
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as c:
        user = new_user(c)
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
        with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=True) as c:
            for u in users:
                c.execute("delete from auth.users where id = %s", (u,))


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
    assert first.claim is not None and store.fail(req, first.claim, None)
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
        total = total_questions_for_day(c, usage_date=utc_today())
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
