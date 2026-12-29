"""The question store against the in-memory database: claim cases, caps, slots, fence, order.

tests/test_db_questions.py runs the same rules against the development database (marker db).
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

import psycopg
import pytest

import app.db.pool
from app.db import Database
from app.db.repositories.analysis_runs import NewAnalysisRun, RunTelemetry
from app.db.repositories.messages import Claim
from app.errors import (
    AppError,
    DailyLimitError,
    GlobalLimitError,
    InvalidParametersError,
    NotFoundError,
    QuestionInProgressError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from app.questions.slots import SlotPool
from app.questions.store import ANSWER_GONE_MESSAGE, DbQuestionStore, QuestionRequest
from app.schemas.conversations import Clarification, QuestionResponse
from app.usage import utc_day
from tests.conftest import make_settings
from tests.fakes import FakeDatasetDb
from tests.questions.helpers import message_rows, seed_conversation, seed_dataset

USER, OTHER = uuid.uuid4(), uuid.uuid4()


@dataclass
class World:
    db: FakeDatasetDb
    database: Database
    store: DbQuestionStore
    slots: SlotPool
    dataset_id: uuid.UUID
    version_id: uuid.UUID
    conversation_id: uuid.UUID

    def request(self, content: str = "Total sales?", **overrides: Any) -> QuestionRequest:
        values: dict[str, Any] = {
            "user_id": USER,
            "is_guest": False,
            "conversation_id": self.conversation_id,
            "client_message_id": uuid.uuid4(),
            "content": content,
        }
        values.update(overrides)
        return QuestionRequest(**values)

    def run(self, status: str = "success", tool: str = "aggregate_metric") -> NewAnalysisRun:
        return NewAnalysisRun(
            version_id=self.version_id,
            tool_name=tool,
            parameters={},
            status=status,  # type: ignore[arg-type]
            conversation_id=self.conversation_id,
            telemetry=RunTelemetry(
                model="claude-opus-5-5", effort="medium", prompt_version="v4", input_tokens=10
            ),
        )

    def answer(self, req: QuestionRequest) -> Claim:
        """Claim and finish a question, as a successful run would."""
        result = self.store.claim(req, self.slots)
        assert result.claim is not None
        saved = self.store.finish(req, result.claim, self.run(), build)
        self.slots.release()
        assert saved is not None
        return result.claim

    def questions_counted(self, user: uuid.UUID = USER) -> int:
        return self.db.state.usage.get(user, (0, 0))[0]


def build(run_id: uuid.UUID, answer_id: uuid.UUID) -> tuple[str, dict[str, Any]]:
    """A valid saved answer (a clarification; the ids are what the tests check)."""
    response = QuestionResponse(
        kind="clarification",
        conversation_id=uuid.uuid4(),
        user_message_id=uuid.uuid4(),
        message_id=answer_id,
        analysis_run_id=run_id,
        clarification=Clarification(question="Which period?"),
    )
    return "Total sales were $10.00.", response.model_dump(mode="json")


def make_world(monkeypatch: pytest.MonkeyPatch, **settings: Any) -> World:
    db = FakeDatasetDb()
    monkeypatch.setattr(app.db.pool, "ConnectionPool", db)
    s = make_settings(**settings)
    database = Database(s)
    dataset_id, version_id = seed_dataset(db, USER)
    conversation_id = seed_conversation(database, USER, dataset_id)
    return World(
        db,
        database,
        DbQuestionStore(database, s),
        SlotPool(2),
        dataset_id,
        version_id,
        conversation_id,
    )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    w = make_world(monkeypatch)
    yield w
    w.database.close()


# ----- the client_message_id cases -----


def test_a_new_question_is_saved_pending_counted_and_holds_a_slot(world: World) -> None:
    req = world.request()
    result = world.store.claim(req, world.slots)
    assert result.kind == "run" and result.claim is not None
    assert result.dataset_id == world.dataset_id
    [row] = message_rows(world.db, client_message_id=req.client_message_id)
    assert row["status"] == "pending" and row["created_at"] == result.claim.claimed_at
    assert world.questions_counted() == 1 and world.slots.in_use == 1


def test_an_answered_question_returns_the_saved_answer_without_a_count(world: World) -> None:
    req = world.request()
    world.answer(req)
    again = world.store.claim(req, world.slots)
    assert again.kind == "answered" and again.answer is not None
    assert again.answer["schema_version"] == 1
    assert world.questions_counted() == 1 and world.slots.in_use == 0


def test_an_answered_question_whose_run_is_gone_is_a_clear_404(world: World) -> None:
    req = world.request()
    world.answer(req)
    world.db.state.messages = [m for m in world.db.state.messages if m["role"] == "user"]
    with pytest.raises(NotFoundError) as caught:
        world.store.claim(req, world.slots)
    assert caught.value.message == ANSWER_GONE_MESSAGE and world.slots.in_use == 0


def test_a_running_question_is_409_and_not_run_twice(world: World) -> None:
    req = world.request()
    world.store.claim(req, world.slots)
    with pytest.raises(QuestionInProgressError) as caught:
        world.store.claim(req, world.slots)
    assert caught.value.status_code == 409 and caught.value.retry_after == 5
    assert world.questions_counted() == 1 and world.slots.in_use == 1


def test_the_same_id_with_different_text_is_refused(world: World) -> None:
    req = world.request()
    world.answer(req)
    with pytest.raises(InvalidParametersError, match="different question"):
        world.store.claim(replace(req, content="Something else?"), world.slots)
    assert world.questions_counted() == 1


def test_a_failed_question_runs_again_counted_again_on_the_same_message(world: World) -> None:
    req = world.request()
    first = world.store.claim(req, world.slots)
    assert first.claim is not None
    assert world.store.fail(req, first.claim, None, refund=False)
    world.slots.release()
    second = world.store.claim(req, world.slots)
    assert second.claim is not None
    assert second.claim.message_id == first.claim.message_id
    assert second.claim.claimed_at > first.claim.claimed_at
    assert world.questions_counted() == 2
    [row] = message_rows(world.db, client_message_id=req.client_message_id)
    assert row["status"] == "pending"


def test_a_pending_question_older_than_the_lease_runs_again(world: World) -> None:
    req = world.request()
    first = world.store.claim(req, world.slots)
    world.slots.release()  # the run that held it died
    world.db.clock_offset = timedelta(seconds=129)
    with pytest.raises(QuestionInProgressError):
        world.store.claim(req, world.slots)
    world.db.clock_offset = timedelta(seconds=131)  # lease 100 + 30
    second = world.store.claim(req, world.slots)
    assert second.kind == "run" and second.claim is not None and first.claim is not None
    assert second.claim.message_id == first.claim.message_id
    assert world.questions_counted() == 2


def test_another_users_conversation_is_404_and_nothing_is_saved(world: World) -> None:
    with pytest.raises(NotFoundError):
        world.store.claim(world.request(user_id=OTHER), world.slots)
    assert world.db.state.messages == [] and world.questions_counted(OTHER) == 0
    assert world.slots.in_use == 0


# ----- slots -----


def test_without_a_free_slot_only_a_new_run_is_refused(world: World) -> None:
    answered, running = world.request("a?"), world.request("b?")
    world.answer(answered)
    world.store.claim(running, world.slots)
    assert world.slots.try_acquire()  # now every slot is busy
    assert world.store.claim(answered, world.slots).kind == "answered"
    with pytest.raises(QuestionInProgressError):
        world.store.claim(running, world.slots)
    with pytest.raises(InvalidParametersError):
        world.store.claim(replace(answered, content="changed?"), world.slots)
    with pytest.raises(NotFoundError):
        world.store.claim(world.request(user_id=OTHER), world.slots)
    counted = world.questions_counted()
    fresh = world.request("c?")
    with pytest.raises(ServiceUnavailableError) as caught:
        world.store.claim(fresh, world.slots)
    assert caught.value.retry_after == 5
    assert message_rows(world.db, client_message_id=fresh.client_message_id) == []
    assert world.questions_counted() == counted and world.slots.in_use == 2


@pytest.mark.parametrize(
    "failure",
    [psycopg.OperationalError("lost"), psycopg.errors.QueryCanceled("slow")],
)
def test_the_slot_is_released_when_the_claim_fails(world: World, failure: Exception) -> None:
    from app.db.repositories import messages as messages_repo

    world.db.fail_on[messages_repo._CLAIM_QUESTION_SQL] = lambda: failure
    with pytest.raises(ServiceUnavailableError):
        world.store.claim(world.request(), world.slots)
    assert world.slots.in_use == 0
    assert world.db.state.messages == [] and world.questions_counted() == 0


def test_a_purged_guest_is_401_and_the_slot_is_released(world: World) -> None:
    world.db.deleted_users.add(USER)
    with pytest.raises(UnauthorizedError):
        world.store.claim(world.request(), world.slots)
    assert world.slots.in_use == 0


# ----- caps -----


@pytest.mark.parametrize(("guest", "cap"), [(False, 30), (True, 15)])
def test_the_daily_cap_refuses_before_saving_or_counting(
    world: World, guest: bool, cap: int
) -> None:
    world.db.state.usage[USER] = (cap - 1, 0)
    world.store.claim(world.request("last?", is_guest=guest), world.slots)
    assert world.questions_counted() == cap
    over = world.request("over?", is_guest=guest)
    with pytest.raises(DailyLimitError) as caught:
        world.store.claim(over, world.slots)
    assert caught.value.code == "daily_limit"
    assert message_rows(world.db, client_message_id=over.client_message_id) == []
    assert world.questions_counted() == cap and world.slots.in_use == 1


def test_the_global_cap_counts_every_user(world: World) -> None:
    world.db.state.usage[OTHER] = (150, 0)
    with pytest.raises(GlobalLimitError) as caught:
        world.store.claim(world.request(), world.slots)
    assert caught.value.code == "global_limit" and caught.value.status_code == 429
    assert world.db.state.messages == [] and world.slots.in_use == 0


def test_guests_together_stop_at_their_share_of_the_global_cap(world: World) -> None:
    """Security review step 7.4 (B-M2): scripted guest accounts cannot use up the day."""
    world.db.state.guests.add(OTHER)
    world.db.state.usage[OTHER] = (100, 0)  # all guests' share (default 100 of 150)
    with pytest.raises(GlobalLimitError) as caught:
        world.store.claim(world.request(is_guest=True), world.slots)
    assert caught.value.code == "global_limit"
    assert world.db.state.messages == [] and world.slots.in_use == 0
    # A registered user still has the rest of the global cap.
    assert world.store.claim(world.request(), world.slots).kind == "run"


def test_a_guest_under_the_guests_share_is_answered(world: World) -> None:
    world.db.state.guests.add(OTHER)
    world.db.state.usage[OTHER] = (99, 0)
    assert world.store.claim(world.request(is_guest=True), world.slots).kind == "run"


def test_removing_users_never_reopens_either_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-105: the day's totals (ops.daily_question_totals) keep the questions of users removed
    since (the guest purge, an account deletion), so neither cap opens again."""
    small = make_world(monkeypatch, global_daily_questions=3, global_daily_guest_questions=1)
    try:
        guest_dataset, _ = seed_dataset(small.db, OTHER)
        guest_cid = seed_conversation(small.database, OTHER, guest_dataset)

        def guest(content: str) -> QuestionRequest:
            return small.request(content, user_id=OTHER, is_guest=True, conversation_id=guest_cid)

        def ask(req: QuestionRequest) -> None:
            assert small.store.claim(req, small.slots).kind == "run"
            small.slots.release()

        ask(guest("g1?"))  # the guests' only place
        ask(small.request("r1?"))
        small.db.state.usage.clear()  # both users purged or deleted: their rows cascade away
        with pytest.raises(GlobalLimitError):  # the guests' share stays used
            small.store.claim(guest("g2?"), small.slots)
        ask(small.request("r2?"))  # the global cap's last place (3)
        small.db.state.usage.clear()
        with pytest.raises(GlobalLimitError):  # the global cap stays reached
            small.store.claim(small.request("r3?"), small.slots)
        assert (small.db.state.total_questions, small.db.state.total_guest_questions) == (3, 1)
    finally:
        small.database.close()


def test_the_live_sums_still_hold_the_caps_when_the_totals_lag(world: World) -> None:
    """Safety net: each cap is compared with the greater of the stored total and the live sum,
    so missing triggers (totals left behind) fall back to the old sums."""
    world.db.state.usage[OTHER] = (150, 0)  # written without the totals moving
    assert world.db.state.total_questions == 0
    with pytest.raises(GlobalLimitError):
        world.store.claim(world.request(), world.slots)


def test_another_missing_relation_is_not_reported_as_migration_012(world: World) -> None:
    """Only a missing ops.daily_question_totals names 012; anything else propagates as is."""
    from psycopg import errors as pg_errors

    from app.db.repositories import messages as messages_repo

    world.db.fail_on[messages_repo._CLAIM_QUESTION_SQL] = lambda: pg_errors.UndefinedTable(
        'relation "public.usage_counters" does not exist'
    )
    with pytest.raises(pg_errors.UndefinedTable):
        world.store.claim(world.request(), world.slots)
    assert world.db.state.messages == [] and world.slots.in_use == 0


def test_a_missing_migration_refuses_with_503_and_logs_it(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """Deployed before migration 012: the claim reads a table that does not exist."""
    from psycopg import errors as pg_errors

    from app.db.repositories import messages as messages_repo

    world.db.fail_on[messages_repo._CLAIM_QUESTION_SQL] = lambda: pg_errors.UndefinedTable(
        'relation "ops.daily_question_totals" does not exist'
    )
    with caplog.at_level(logging.ERROR), pytest.raises(ServiceUnavailableError) as caught:
        world.store.claim(world.request(), world.slots)
    assert caught.value.code == "service_unavailable" and caught.value.status_code == 503
    assert "database migration 012_daily_question_totals is not applied" in caplog.text
    assert any(r.levelno == logging.ERROR and r.exc_info for r in caplog.records)
    assert world.db.state.messages == [] and world.slots.in_use == 0
    assert world.questions_counted() == 0


def test_a_rerun_is_refused_by_the_cap_too(world: World) -> None:
    req = world.request()
    first = world.store.claim(req, world.slots)
    assert first.claim is not None
    world.store.fail(req, first.claim, None, refund=False)
    world.slots.release()
    world.db.state.usage[USER] = (30, 0)
    with pytest.raises(DailyLimitError):
        world.store.claim(req, world.slots)
    [row] = message_rows(world.db, client_message_id=req.client_message_id)
    assert row["status"] == "failed"


def _under_the_user_lock(world: World) -> list[str]:
    from app.db.repositories import messages as messages_repo

    sent = world.db.statements
    return sent[sent.index(messages_repo.LOCK_USER_SQL) + 1 :]


@pytest.mark.parametrize("usage", [0, 30])  # a claim that runs; one refused at the cap
def test_a_claim_holds_the_locks_for_four_statements(world: World, usage: int) -> None:
    # Every claim of this user, and every counted claim, waits for these locks (a wait over
    # LOCK_WAIT_S is 503): the conversation, the global key, the question's row, then one
    # statement that claims, checks the caps and counts. The commit follows.
    from app.db.repositories import conversations as conversations_repo
    from app.db.repositories import messages as messages_repo

    world.db.state.usage[USER] = (usage, 0)
    world.db.statements.clear()
    try:
        world.store.claim(world.request(), world.slots)
    except DailyLimitError:
        assert usage == 30
    assert _under_the_user_lock(world) == [
        conversations_repo._LOCK_OWNED_CONVERSATION_SQL,
        messages_repo.LOCK_GLOBAL_SQL,
        messages_repo._FIND_QUESTION_LOCKED_SQL,
        messages_repo._CLAIM_QUESTION_SQL,
    ]


def test_a_rerun_holds_the_locks_for_four_statements_too(world: World) -> None:
    from app.db.repositories import messages as messages_repo

    req = world.request()
    first = world.store.claim(req, world.slots)
    assert first.claim is not None and world.store.fail(req, first.claim, None, refund=True)
    world.db.statements.clear()
    assert world.store.claim(req, world.slots).kind == "run"
    under = _under_the_user_lock(world)
    assert len(under) == 4 and under[-1] == messages_repo._CLAIM_QUESTION_SQL
    assert world.questions_counted() == 1


def _together(count: int, action: Any) -> list[Any]:
    results: list[Any] = [None] * count
    start = threading.Barrier(count)

    def go(i: int) -> None:
        start.wait()
        try:
            results[i] = action(i)
        except AppError as exc:
            results[i] = exc

    threads = [threading.Thread(target=go, args=(i,)) for i in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def test_simultaneous_requests_with_one_id_start_one_run(monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(monkeypatch)
    w.slots = SlotPool(16)
    req = w.request()
    results = _together(8, lambda _: w.store.claim(req, w.slots))
    runs = [r for r in results if not isinstance(r, AppError)]
    assert len(runs) == 1
    assert all(isinstance(r, QuestionInProgressError) for r in results if r not in runs)
    assert w.questions_counted() == 1 and w.slots.in_use == 1


def test_simultaneous_retries_of_a_failed_question_start_one_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = make_world(monkeypatch)
    w.slots = SlotPool(16)
    req = w.request()
    first = w.store.claim(req, w.slots)
    assert first.claim is not None
    w.store.fail(req, first.claim, None, refund=False)
    w.slots.release()
    results = _together(8, lambda _: w.store.claim(req, w.slots))
    assert sum(not isinstance(r, AppError) for r in results) == 1
    assert w.questions_counted() == 2


def test_simultaneous_questions_never_pass_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(monkeypatch, daily_questions_registered=3)
    w.slots = SlotPool(16)
    results = _together(10, lambda i: w.store.claim(w.request(f"q{i}?"), w.slots))
    assert sum(not isinstance(r, AppError) for r in results) == 3
    assert sum(isinstance(r, DailyLimitError) for r in results) == 7
    assert w.questions_counted() == 3 and len(w.db.state.messages) == 3


# ----- finish, fail and the fence -----


def test_finish_saves_run_answer_and_status_together(world: World) -> None:
    req = world.request()
    claim = world.answer(req)
    [run] = world.db.state.runs
    assert run["conversation_id"] == world.conversation_id
    assert run["model"] == "claude-opus-5-5" and run["prompt_version"] == "v4"
    question, answer = message_rows(world.db, conversation_id=world.conversation_id)
    assert question["status"] == "complete" and question["analysis_run_id"] == run["id"]
    assert answer["role"] == "assistant" and answer["analysis_run_id"] == run["id"]
    assert answer["answer_json"]["message_id"] == str(answer["id"])
    assert answer["created_at"] > claim.claimed_at


def test_an_answer_is_after_its_question_also_after_a_rerun(world: World) -> None:
    req = world.request()
    first = world.store.claim(req, world.slots)
    assert first.claim is not None
    world.store.fail(req, first.claim, None, refund=False)
    world.slots.release()
    world.db.clock_offset = timedelta(seconds=-5)  # the database clock moves back a little
    world.answer(req)
    question, answer = message_rows(world.db, conversation_id=world.conversation_id)
    assert question["created_at"] < answer["created_at"]


def test_a_lost_claim_writes_nothing(world: World) -> None:
    req = world.request()
    first = world.store.claim(req, world.slots)
    assert first.claim is not None
    world.store.fail(req, first.claim, None, refund=False)  # e.g. the shutdown hook
    second = world.store.claim(req, world.slots)  # a retry takes the question over
    assert second.claim is not None
    assert world.store.finish(req, first.claim, world.run(), build) is None
    assert not world.store.fail(req, first.claim, world.run("failed"), refund=False)
    assert world.db.state.runs == []
    [row] = message_rows(world.db, client_message_id=req.client_message_id)
    assert row["status"] == "pending" and row["created_at"] == second.claim.claimed_at


def test_a_failing_finish_writes_nothing_and_raises(world: World) -> None:
    from app.db.repositories import messages as messages_repo

    req = world.request()
    result = world.store.claim(req, world.slots)
    assert result.claim is not None
    world.db.fail_with_operational_error(messages_repo._INSERT_ANSWER_SQL)
    with pytest.raises(ServiceUnavailableError):
        world.store.finish(req, result.claim, world.run(), build)
    assert world.db.state.runs == []
    [row] = message_rows(world.db, client_message_id=req.client_message_id)
    assert row["status"] == "pending"


def test_fail_records_the_run_and_the_status(world: World) -> None:
    req = world.request()
    result = world.store.claim(req, world.slots)
    assert result.claim is not None
    assert world.store.fail(req, result.claim, world.run("failed", tool="no_tool"), refund=False)
    [run] = world.db.state.runs
    assert run["tool_name"] == "no_tool" and run["status"] == "failed"
    assert message_rows(world.db, client_message_id=req.client_message_id)[0]["status"] == (
        "failed"
    )


def test_lookup_finds_only_saved_answers(world: World) -> None:
    done, running = world.request("a?"), world.request("b?")
    world.answer(done)
    world.store.claim(running, world.slots)
    assert world.store.lookup(done) is not None
    assert world.store.lookup(running) is None


def test_history_has_only_completed_turns_oldest_first(world: World) -> None:
    world.answer(world.request("first?"))
    failed = world.request("failed?")
    result = world.store.claim(failed, world.slots)
    assert result.claim is not None
    world.store.fail(failed, result.claim, None, refund=False)
    world.slots.release()
    world.store.claim(world.request("pending?"), world.slots)
    world.slots.release()
    world.answer(world.request("second?"))
    history = world.store.history(world.request(), world.dataset_id)
    assert [(t.role, t.content) for t in history.turns] == [
        ("user", "first?"),
        ("assistant", "Total sales were $10.00."),
        ("user", "second?"),
        ("assistant", "Total sales were $10.00."),
    ]
    assert history.profile is None


def test_history_keeps_the_last_six_turns(world: World) -> None:
    for i in range(8):
        world.answer(world.request(f"q{i}?"))
    turns = world.store.history(world.request(), world.dataset_id).turns
    assert len(turns) == 12 and turns[0].content == "q2?" and turns[-2].content == "q7?"


def test_fail_claims_marks_running_questions_failed(world: World) -> None:
    a, b = world.request("a?"), world.request("b?")
    claims = []
    for req in (a, b):
        result = world.store.claim(req, world.slots)
        assert result.claim is not None
        claims.append((req, result.claim))
    assert world.store.fail_claims(claims) == 2
    assert {m["status"] for m in world.db.state.messages} == {"failed"}
    assert world.questions_counted() == 2  # billing unknown: they keep their count


# ----- refunds after service failures (TD-066) -----


def test_a_refund_gives_the_question_back_once_on_its_claim_day(world: World) -> None:
    req = world.request()
    first = world.store.claim(req, world.slots)
    assert first.claim is not None and world.questions_counted() == 1
    assert world.store.fail(req, first.claim, None, refund=True)
    assert world.questions_counted() == 0
    assert world.db.refund_days == [utc_day(first.claim.claimed_at)]
    # The same claim again (a second failure path): fenced, nothing given back twice.
    assert not world.store.fail(req, first.claim, None, refund=True)
    assert world.db.refund_days == [utc_day(first.claim.claimed_at)]


def test_a_refunded_question_is_counted_once_when_asked_again(world: World) -> None:
    req = world.request()
    first = world.store.claim(req, world.slots)
    assert first.claim is not None
    world.store.fail(req, first.claim, None, refund=True)
    world.slots.release()
    world.answer(req)
    assert world.questions_counted() == 1


def test_a_lost_claim_gives_nothing_back(world: World) -> None:
    req = world.request()
    first = world.store.claim(req, world.slots)
    assert first.claim is not None
    world.store.fail(req, first.claim, None, refund=False)  # e.g. the shutdown hook
    world.slots.release()
    world.store.claim(req, world.slots)  # a retry takes it over and is counted
    assert world.questions_counted() == 2
    assert not world.store.fail(req, first.claim, None, refund=True)  # the old run
    assert world.questions_counted() == 2 and world.db.refund_days == []


def test_a_refund_frees_exactly_one_place_under_the_global_cap(world: World) -> None:
    world.db.state.usage[OTHER] = (149, 0)
    req = world.request()
    running = world.store.claim(req, world.slots)  # the 150th, still running
    assert running.claim is not None
    with pytest.raises(GlobalLimitError):
        world.store.claim(world.request("one more?"), world.slots)
    assert world.store.fail(req, running.claim, None, refund=True)  # no longer running
    world.slots.release()
    world.store.claim(world.request("next?"), world.slots)
    with pytest.raises(GlobalLimitError):
        world.store.claim(world.request("and another?"), world.slots)


# ----- security review fixes (M1, L3, L4) -----


def _locks(world: World) -> list[str]:
    from app.db.repositories import messages as messages_repo

    lock_sql = {messages_repo.LOCK_USER_SQL, messages_repo.LOCK_GLOBAL_SQL}
    return [s for s in world.db.statements if s in lock_sql]


def test_404s_replays_409s_and_422s_take_no_question_lock(world: World) -> None:
    answered, running = world.request("a?"), world.request("b?")
    world.answer(answered)
    world.store.claim(running, world.slots)
    world.db.statements.clear()
    with pytest.raises(NotFoundError):
        world.store.claim(world.request(user_id=OTHER), world.slots)
    assert world.store.claim(answered, world.slots).kind == "answered"
    with pytest.raises(QuestionInProgressError):
        world.store.claim(running, world.slots)
    with pytest.raises(InvalidParametersError):
        world.store.claim(replace(answered, content="changed?"), world.slots)
    assert _locks(world) == []


def test_a_counted_claim_takes_the_users_lock_then_the_global_lock(world: World) -> None:
    from app.db.repositories import messages as messages_repo

    world.db.statements.clear()
    world.store.claim(world.request(), world.slots)
    assert _locks(world) == [messages_repo.LOCK_USER_SQL, messages_repo.LOCK_GLOBAL_SQL]


def test_a_lock_wait_over_the_limit_is_503_with_retry_after(world: World) -> None:
    from app.db.repositories import messages as messages_repo

    world.db.fail_on[messages_repo.LOCK_GLOBAL_SQL] = lambda: psycopg.errors.LockNotAvailable(
        "lock timeout"
    )
    with pytest.raises(ServiceUnavailableError) as caught:
        world.store.claim(world.request(), world.slots)
    assert caught.value.retry_after == 5
    assert world.slots.in_use == 0 and world.db.state.messages == []
    assert world.questions_counted() == 0


def test_a_saved_answer_in_an_old_shape_is_a_clear_404_without_its_text_logged(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    req = world.request()
    world.answer(req)
    for m in world.db.state.messages:
        if m["role"] == "assistant":
            m["answer_json"] = {"schema_version": 1, "kind": "answer", "secret": "Acme margin"}
    with caplog.at_level(logging.DEBUG), pytest.raises(NotFoundError) as caught:
        world.store.claim(req, world.slots)
    assert caught.value.message == ANSWER_GONE_MESSAGE
    assert "Acme" not in caplog.text and world.slots.in_use == 0


def test_a_dataset_deleted_before_the_save_fails_the_question_with_404(world: World) -> None:
    req = world.request()
    result = world.store.claim(req, world.slots)
    assert result.claim is not None
    world.db.state.versions[world.version_id]["status"] = "failed"  # no longer readable
    with pytest.raises(NotFoundError):
        world.store.finish(req, result.claim, world.run(), build)
    [row] = message_rows(world.db, client_message_id=req.client_message_id)
    assert row["status"] == "failed" and world.db.state.runs == []


def test_a_question_answered_between_the_two_phases_is_returned_not_run(world: World) -> None:
    from app.db.repositories import messages as messages_repo

    other = world.request("Total sales?")
    world.answer(other)
    req = world.request("Total sales?")
    counted = world.questions_counted()

    def answered_meanwhile(state: Any) -> None:  # another request finished this question
        for m in state.messages:
            if m["client_message_id"] == other.client_message_id:
                m["client_message_id"] = req.client_message_id

    world.db.before[messages_repo.LOCK_USER_SQL] = answered_meanwhile
    result = world.store.claim(req, world.slots)
    assert result.kind == "answered" and result.answer is not None
    assert world.slots.in_use == 0 and world.questions_counted() == counted


def test_a_question_claimed_between_the_two_phases_is_409_not_run(world: World) -> None:
    from app.db.repositories import messages as messages_repo

    req = world.request()

    def claimed_meanwhile(state: Any) -> None:  # another request claimed it first
        state.messages.append(
            {
                "id": uuid.uuid4(),
                "conversation_id": world.conversation_id,
                "user_id": USER,
                "role": "user",
                "content": req.content,
                "analysis_run_id": None,
                "answer_json": None,
                "status": "pending",
                "client_message_id": req.client_message_id,
                "created_at": world.db.now(),
            }
        )

    world.db.before[messages_repo.LOCK_USER_SQL] = claimed_meanwhile
    with pytest.raises(QuestionInProgressError):
        world.store.claim(req, world.slots)
    assert world.slots.in_use == 0 and world.questions_counted() == 0


def test_only_the_locked_phase_locks_the_question_row(world: World) -> None:
    from app.db.repositories import messages as messages_repo

    answered = world.request()
    world.answer(answered)
    world.db.statements.clear()
    world.store.claim(answered, world.slots)  # a replay
    assert messages_repo._FIND_QUESTION_LOCKED_SQL not in world.db.statements
    world.store.claim(world.request("new?"), world.slots)  # a counted claim
    assert messages_repo._FIND_QUESTION_LOCKED_SQL in world.db.statements


def test_a_refund_with_nothing_to_give_back_is_logged(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    req = world.request()
    first = world.store.claim(req, world.slots)
    assert first.claim is not None
    world.db.state.usage[USER] = (0, 0)  # the counters drifted (e.g. a manual reset)
    with caplog.at_level(logging.WARNING):
        assert world.store.fail(req, first.claim, None, refund=True)
    assert "question refund found nothing to give back" in caplog.text
    [row] = message_rows(world.db, client_message_id=req.client_message_id)
    assert row["status"] == "failed" and world.questions_counted() == 0
