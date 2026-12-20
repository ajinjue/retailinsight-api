"""Daily questions given back after service failures (TD-066), through the real question flow.

A question that fails for a service reason before any billed Claude call is not counted; a
billed failure, a not_found and every saved reply keep their count. A retry with the same
client_message_id is counted again (as before), so "busy + automatic retry" uses 1 question
when the busy call was the first one. The edge recorded as TD-073 (a billed call, then busy,
then the retry: 2) is pinned here too.
"""

from __future__ import annotations

from typing import Any

import httpx2

from app.ai.orchestrator import Outcome, QuestionJob, answer_question
from app.errors import (
    AppError,
    LlmBusyError,
    LlmUnavailableError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.questions.slots import SlotPool
from app.questions.store import QuestionRequest, refundable
from app.usage import utc_day
from tests.ai.fakes import error_response
from tests.ai.test_orchestrator import SUM, USER, good_draft, routed
from tests.ai.test_orchestrator import world_factory as world_factory  # noqa: F401 - fixture
from tests.questions.helpers import message_rows

# Busy with a wait longer than the time left: llm_busy at once, with no retry inside the call.
BUSY = {"retry-after-ms": "120000", "retry-after": "120"}
BAD = {"metric": "no_such_column", "agg": "sum"}  # invalid: Claude is asked once more


def busy() -> httpx2.Response:
    return error_response(429, BUSY)


def used(w: Any) -> int:
    return int(w.db.state.usage.get(USER, (0, 0))[0])


def ask(w: Any, req: QuestionRequest) -> Outcome:
    """Claim and run this request (a retry reuses the same client_message_id)."""
    claimed = w.deps.store.claim(req, SlotPool(4))
    assert claimed.claim is not None and claimed.dataset_id is not None
    job = QuestionJob(req, claimed.claim, claimed.dataset_id, w.time.deadline(100.0))
    return answer_question(job, w.deps, w.stages.append)


# ----- the decision -----


def test_only_unbilled_service_failures_are_refundable() -> None:
    for error in (LlmBusyError(), ServiceUnavailableError(), AppError(), None):
        assert refundable(error, billed=False)
        assert not refundable(error, billed=True)
    assert not refundable(NotFoundError(), billed=False)
    sent = LlmUnavailableError()
    sent.possibly_billed = True  # a request sent without a reply (security review M1)
    assert not refundable(sent, billed=False)


# ----- through the flow -----


def test_an_unbilled_failure_is_given_back(world_factory: Any) -> None:
    w = world_factory([busy()])
    req = w.request()
    outcome = ask(w, req)
    assert outcome.error is not None and outcome.error.code == "llm_busy"
    assert used(w) == 0
    [row] = message_rows(w.db, client_message_id=req.client_message_id)
    assert row["status"] == "failed"
    assert w.db.refund_days == [utc_day(row["created_at"])]  # the claim's own day


def test_busy_then_the_automatic_retry_uses_one_question(world_factory: Any) -> None:
    w = world_factory([busy(), routed("aggregate_metric", SUM), good_draft()])
    req = w.request()
    first = ask(w, req)
    assert first.error is not None and first.error.code == "llm_busy"
    retry = ask(w, req)  # the website's automatic retry: same client_message_id
    assert retry.response is not None and retry.response["kind"] == "answer"
    assert used(w) == 1


def test_a_billed_failure_keeps_its_count(world_factory: Any) -> None:
    # The first routing call is billed (invalid arguments); the retry call is busy.
    w = world_factory([routed("aggregate_metric", BAD), busy()])
    outcome = ask(w, w.request())
    assert outcome.error is not None and outcome.error.code == "llm_busy"
    assert used(w) == 1 and w.db.refund_days == []


def test_a_billed_failure_then_its_retry_uses_two_questions(world_factory: Any) -> None:
    # The accepted edge (TD-073): no per-question marker without a migration.
    w = world_factory(
        [routed("aggregate_metric", BAD), busy(), routed("aggregate_metric", SUM), good_draft()]
    )
    req = w.request()
    assert ask(w, req).error is not None
    assert ask(w, req).response is not None
    assert used(w) == 2


def test_a_failure_to_save_after_billed_calls_keeps_its_count(world_factory: Any) -> None:
    from app.db.repositories import messages as messages_repo

    w = world_factory([routed("aggregate_metric", SUM), good_draft()])
    w.db.fail_with_operational_error(messages_repo._INSERT_ANSWER_SQL)
    outcome = ask(w, w.request())
    assert outcome.error is not None and outcome.error.code == "service_unavailable"
    assert used(w) == 1


def test_a_dataset_deleted_meanwhile_keeps_its_count(world_factory: Any) -> None:
    w = world_factory([])
    w.storage.objects.clear()  # not_found before any Claude call
    outcome = ask(w, w.request())
    assert outcome.error is not None and outcome.error.code == "not_found"
    assert used(w) == 1 and w.db.refund_days == []


def test_replies_without_an_answer_still_count(world_factory: Any) -> None:
    clarify = routed("ask_clarification", {"question": "Which metric?", "options": []})
    w = world_factory([clarify])
    outcome = ask(w, w.request())
    assert outcome.response is not None
    assert used(w) == 1


def test_error_replies_from_anthropic_are_given_back(world_factory: Any) -> None:
    w = world_factory([error_response(503)] * 3)  # every attempt answered 5xx: not billed
    outcome = ask(w, w.request())
    assert outcome.error is not None and outcome.error.code == "llm_unavailable"
    assert used(w) == 0


def test_a_timed_out_call_keeps_its_count(world_factory: Any) -> None:
    # Sent with no reply: Anthropic may still bill it (security review M1).
    slow = httpx2.ReadTimeout("slow")
    w = world_factory([slow, slow, slow])
    outcome = ask(w, w.request())
    assert outcome.error is not None and outcome.error.code == "llm_unavailable"
    assert used(w) == 1 and w.db.refund_days == []


def test_a_timeout_then_busy_keeps_its_count(world_factory: Any) -> None:
    # The first attempt timed out (possibly billed); the retry was busy.
    w = world_factory([httpx2.ReadTimeout("slow"), busy()])
    outcome = ask(w, w.request())
    assert outcome.error is not None and outcome.error.code == "llm_busy"
    assert used(w) == 1
