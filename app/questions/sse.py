"""Server-Sent Events for POST /api/conversations/{id}/messages/stream.

The stream is an async generator on the event loop (the endpoint itself is a plain def that
claims the question first, so ownership, id and cap errors are normal HTTP errors). Nothing
here blocks or runs pandas: it only forwards the job's events. While it waits it sends a
comment line every SSE_HEARTBEAT_S, also while Claude or a tool is working in the job's
thread, so proxies keep the connection open.

Event order: stage events, then exactly one result or error event (the Appendix C error
detail). At QUESTION_WAIT_S from the claim, a still-running question ends the stream with
question_in_progress; the job goes on, and a retry with the same id gets the saved answer.
If the browser disconnects, the generator is closed and the job carries on.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel

from app.ai.orchestrator import Outcome
from app.errors import AppError, QuestionInProgressError
from app.observability import current_request_id
from app.questions.runner import Job
from app.schemas.conversations import ErrorEvent, ResultEvent, StageEvent
from app.schemas.errors import ErrorDetail

HEARTBEAT = ": heartbeat\n\n"
HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


# JSON leaves these unescaped; the SSE spec ends lines only at CR and LF (both escaped by JSON),
# but a hand-written client may split on them too, so each data line stays one line anywhere.
_LINE_BREAKS = str.maketrans(
    {"\u2028": "\\u2028", "\u2029": "\\u2029", "\x85": "\\u0085"}
)


def frame(event: BaseModel) -> str:
    name = getattr(event, "event", "message")
    data = event.model_dump_json().translate(_LINE_BREAKS)
    return f"event: {name}\ndata: {data}\n\n"


def error_frame(error: AppError) -> str:
    detail = ErrorDetail(
        code=error.code,
        message=error.message,
        request_id=current_request_id(),
        retry_after=error.retry_after,
    )
    return frame(ErrorEvent(error=detail))


def result_frame(response: dict[str, Any]) -> str:
    # The saved answer as stored (validated against the schema on the way out).
    return frame(ResultEvent.model_validate({"data": response}))


def outcome_frame(outcome: Outcome) -> str:
    if outcome.response is not None:
        return result_frame(outcome.response)
    return error_frame(outcome.error or AppError())


async def answered(response: dict[str, Any]) -> AsyncIterator[str]:
    """A repeated question that already has its answer: one result event."""
    yield result_frame(response)


async def follow(job: Job, *, heartbeat_s: float, wait_s: float) -> AsyncIterator[str]:
    """The job's stages and outcome, with heartbeats, for at most wait_s."""
    loop = asyncio.get_running_loop()
    queue = job.subscribe(loop)
    end = loop.time() + wait_s
    try:
        while True:
            left = end - loop.time()
            if left <= 0:
                yield error_frame(QuestionInProgressError())
                return
            try:
                event = await asyncio.wait_for(queue.get(), timeout=min(heartbeat_s, left))
            except TimeoutError:
                yield HEARTBEAT
                continue
            if isinstance(event, Outcome):
                yield outcome_frame(event)
                return
            yield frame(StageEvent(stage=event))
    finally:
        job.unsubscribe(queue)
