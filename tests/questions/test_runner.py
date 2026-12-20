"""The question runner and the event stream: disconnects, slots, failures and shutdown.

The work function is the real orchestrator in the API tests; here a controllable stand-in
plays the long-running question so the thread and event-loop behaviour can be checked
directly. The store is the real DbQuestionStore on the in-memory database.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from app.ai.deadline import Deadline
from app.ai.explain import CheckedDraft, Explanation
from app.ai.orchestrator import Outcome, QuestionJob
from app.errors import LlmUnavailableError, QuestionInProgressError, ServiceUnavailableError
from app.presentation.answer import StructuredAnswer
from app.questions import sse
from app.questions.runner import QuestionRunner
from app.schemas.conversations import Clarification, QuestionResponse
from tests.questions.test_store import World, make_world


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    w = make_world(monkeypatch)
    yield w
    w.database.close()


Work = Callable[[QuestionJob, Any, Callable[[str], None]], Outcome]


def runner_with(world: World, work: Work, **settings: Any) -> QuestionRunner:
    from tests.conftest import make_settings

    runner = QuestionRunner(make_settings(**settings), world.store, work=work)  # type: ignore[arg-type]
    return runner


def claim(world: World, runner: QuestionRunner) -> QuestionJob:
    req = world.request()
    result = world.store.claim(req, runner.slots)
    assert result.claim is not None and result.dataset_id is not None
    return QuestionJob(req, result.claim, result.dataset_id, Deadline(100))


def saving_work(world: World, release: threading.Event) -> Work:
    """Reports two stages, waits for release, then saves an answer like the orchestrator."""

    def work(job: QuestionJob, _: Any, progress: Callable[[str], None]) -> Outcome:
        progress("understanding")
        progress("choosing")
        release.wait(10)

        def build(run_id: uuid.UUID, answer_id: uuid.UUID) -> tuple[str, dict[str, Any]]:
            response = QuestionResponse(
                kind="clarification",
                conversation_id=job.request.conversation_id,
                user_message_id=job.claim.message_id,
                message_id=answer_id,
                analysis_run_id=run_id,
                clarification=Clarification(question="Which?"),
            )
            return "Which?", response.model_dump(mode="json")

        saved = world.store.finish(job.request, job.claim, world.run(), build)
        if saved is None:  # the claim was lost (shutdown): nothing was written
            return Outcome(error=QuestionInProgressError())
        return Outcome(response=saved.answer_json)

    return work


def wait_until(test: Callable[[], bool], timeout_s: float = 5) -> None:
    end = time.monotonic() + timeout_s
    while not test() and time.monotonic() < end:
        time.sleep(0.01)
    assert test()


async def first_frames(job: Any, count: int) -> list[str]:
    stream = sse.follow(job, heartbeat_s=5, wait_s=10)
    frames = [await anext(stream) for _ in range(count)]
    await stream.aclose()  # the browser went away
    return frames


def test_a_disconnected_stream_leaves_the_job_running_and_the_answer_saved(world: World) -> None:
    release = threading.Event()
    runner = runner_with(world, saving_work(world, release))
    question = claim(world, runner)
    job = runner.start(question, deps=None)  # type: ignore[arg-type]
    frames = asyncio.run(first_frames(job, 2))
    assert [f.split("\n")[0] for f in frames] == ["event: stage", "event: stage"]
    release.set()
    outcome = job.wait(5)
    assert outcome is not None and outcome.response is not None
    wait_until(lambda: runner.slots.in_use == 0)
    replay = world.store.claim(question.request, runner.slots)  # the browser asks again
    assert replay.kind == "answered" and replay.answer == outcome.response


def test_a_late_subscriber_gets_every_event_so_far(world: World) -> None:
    release = threading.Event()
    runner = runner_with(world, saving_work(world, release))
    job = runner.start(claim(world, runner), deps=None)  # type: ignore[arg-type]
    release.set()
    job.wait(5)

    async def all_frames() -> list[str]:
        return [f async for f in sse.follow(job, heartbeat_s=5, wait_s=10)]

    frames = asyncio.run(all_frames())
    assert [f.split("\n")[0] for f in frames] == ["event: stage", "event: stage", "event: result"]


def test_a_crashing_worker_releases_its_slot_and_fails_the_question(world: World) -> None:
    def crash(*_: Any) -> Outcome:
        raise RuntimeError("boom")

    runner = runner_with(world, crash)
    question = claim(world, runner)
    job = runner.start(question, deps=None)  # type: ignore[arg-type]
    outcome = job.wait(5)
    assert outcome is not None and outcome.error is not None
    assert outcome.error.code == "internal_error"
    wait_until(lambda: runner.slots.in_use == 0)
    [row] = [m for m in world.db.state.messages if m["id"] == question.claim.message_id]
    assert row["status"] == "failed"
    assert world.questions_counted() == 1  # a billed call may have been made: kept (TD-066)


def test_a_question_whose_thread_cannot_start_is_given_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    runner = runner_with(world, saving_work(world, threading.Event()))
    question = claim(world, runner)
    monkeypatch.setattr(threading.Thread, "start", refuse)
    with pytest.raises(ServiceUnavailableError):
        runner.start(question, deps=None)  # type: ignore[arg-type]
    [row] = [m for m in world.db.state.messages if m["id"] == question.claim.message_id]
    assert row["status"] == "failed" and runner.slots.in_use == 0
    assert world.questions_counted() == 0  # no Claude call was made (TD-066)


def test_an_error_outcome_releases_the_slot(world: World) -> None:
    runner = runner_with(world, lambda *_: Outcome(error=LlmUnavailableError()))
    job = runner.start(claim(world, runner), deps=None)  # type: ignore[arg-type]
    assert job.wait(5) is not None
    wait_until(lambda: runner.slots.in_use == 0 and runner.running == 0)


def test_a_job_never_keeps_the_explanations_drafts(world: World) -> None:
    """TD-053, security review L1: the drafts are for the evaluation, never the endpoints."""
    drafts = Explanation(
        StructuredAnswer(headline="Which?", details=["x"], explanation_source="template"),
        drafts=[CheckedDraft("grounding:number", (), "a draft as Claude wrote it")],
    )
    runner = runner_with(world, lambda *_: Outcome(error=LlmUnavailableError(), explanation=drafts))
    job = runner.start(claim(world, runner), deps=None)  # type: ignore[arg-type]
    outcome = job.wait(5)
    assert outcome is not None and outcome.error is not None and outcome.explanation is None
    assert all(getattr(e, "explanation", None) is None for e in job._events)
    wait_until(lambda: runner.slots.in_use == 0 and runner.running == 0)


def test_shutdown_with_a_running_job_marks_it_failed_within_the_wait(world: World) -> None:
    release = threading.Event()
    runner = runner_with(world, saving_work(world, release))
    question = claim(world, runner)
    runner.start(question, deps=None)  # type: ignore[arg-type]
    started = time.monotonic()
    assert runner.shutdown(0.2) == 1
    assert time.monotonic() - started < 2
    [row] = [m for m in world.db.state.messages if m["id"] == question.claim.message_id]
    assert row["status"] == "failed"
    with pytest.raises(Exception, match="restarting"):
        runner.check_open()
    release.set()  # the late job's save is fenced off
    wait_until(lambda: runner.running == 0)
    assert [m for m in world.db.state.messages if m["role"] == "assistant"] == []


def test_shutdown_without_running_jobs_returns_at_once(world: World) -> None:
    runner = runner_with(world, lambda *_: Outcome(response={}))
    started = time.monotonic()
    assert runner.shutdown(5) == 0
    assert time.monotonic() - started < 1


def test_worker_threads_are_daemons(world: World) -> None:
    release = threading.Event()
    runner = runner_with(world, saving_work(world, release))
    runner.start(claim(world, runner), deps=None)  # type: ignore[arg-type]
    [thread] = [t for t in threading.enumerate() if t.name == "question"]
    assert thread.daemon
    release.set()
    wait_until(lambda: runner.running == 0)


def test_line_breaks_in_answer_text_cannot_add_sse_lines_or_events() -> None:
    hostile = "Line one\nevent: result\r\ndata: {}\u2028\u2029\r\rend"
    response = QuestionResponse(
        kind="clarification",
        conversation_id=uuid.uuid4(),
        user_message_id=uuid.uuid4(),
        message_id=uuid.uuid4(),
        analysis_run_id=uuid.uuid4(),
        clarification=Clarification(question=hostile, options=[hostile]),
    )
    text = sse.result_frame(response.model_dump(mode="json"))
    assert text.endswith("\n\n") and text.count("\n") == 3
    assert "\r" not in text and "\u2028" not in text and "\u2029" not in text
    lines = text.split("\n")
    assert lines[0] == "event: result" and lines[1].startswith("data: ")
    assert json.loads(lines[1][6:])["data"]["clarification"]["question"] == hostile
