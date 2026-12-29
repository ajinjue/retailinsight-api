"""Conversations and questions (PRD 11.6, step 5.1b).

POST /api/conversations                        start a conversation on the user's own ready
                                               dataset or a demo dataset (guests: the demo)
POST /api/conversations/{id}/messages          ask; the answer as JSON
POST /api/conversations/{id}/messages/stream   ask; stages then one result or error (SSE)
PATCH /api/conversations/{id}                  rename (the same title rules as creating one)
DELETE /api/conversations/{id}                 delete it with its messages and runs

Rename and delete work on the user's own conversation only (guests included); another
user's is a 404 like a missing one. A delete while a question is being claimed, answered or
saved is safe: the claim and the save hold the conversation row (app/questions/store.py), so
the question either finishes first and is deleted with the conversation, or finds it gone
(404) and writes nothing. The daily question count never goes down.

Both question routes claim the question first (app/questions/store.py), so another user's
conversation (404), a reused id with other text (422), a question still running (409), the
caps (429) and a full server (503) are normal HTTP errors before any streaming. A repeated
client_message_id that was answered returns the saved answer without a Claude call. The
work runs in app/questions/runner.py, so a client that goes away loses nothing.

The routes are plain def (the claim does database work in FastAPI's thread pool); the stream
body is an async generator that only forwards events (app/questions/sse.py).
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg import errors as pg_errors

from app.ai.deadline import Deadline
from app.ai.orchestrator import Deps, QuestionJob
from app.auth import CurrentUser
from app.config import Settings
from app.db import Database
from app.db.repositories.conversations import (
    create_conversation,
    delete_conversation,
    get_conversation_info,
    rename_conversation,
)
from app.db.repositories.daily_rows import reserve_daily_row
from app.errors import NotFoundError, QuestionInProgressError, UnauthorizedError
from app.questions import sse
from app.questions.runner import Job, QuestionRunner
from app.questions.store import QuestionRequest
from app.ratelimit import limit_writes
from app.schemas.conversations import (
    AskRequest,
    ConversationResponse,
    CreateConversationRequest,
    QuestionResponse,
    StreamEventDoc,
    UpdateConversationRequest,
)
from app.schemas.errors import ErrorResponse

# JSON bodies are small; app/upload_limit.py caps them before FastAPI parses them.
CONVERSATIONS_PATH = re.compile(r"/api/conversations(?:/[^/]+(?:/messages(?:/stream)?)?)?")
MAX_JSON_BODY = 16 * 1024

router = APIRouter(prefix="/conversations", tags=["conversations"])

_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Missing, or not the user's"}
}
_QUESTION_ERRORS: dict[int | str, dict[str, Any]] = {
    **_NOT_FOUND,
    409: {"model": ErrorResponse, "description": "This question is still being answered"},
    422: {"model": ErrorResponse, "description": "Invalid request, or an id reused for other text"},
    429: {"model": ErrorResponse, "description": "Daily or global question limit reached"},
}


@router.post(
    "",
    status_code=201,
    dependencies=[Depends(limit_writes)],  # creates rows (TD-019)
    responses={
        **_NOT_FOUND,
        422: {"model": ErrorResponse, "description": "Invalid request"},
    },
)
def start_conversation(
    user: CurrentUser, request: Request, body: CreateConversationRequest
) -> ConversationResponse:
    database: Database = request.app.state.database
    settings: Settings = request.app.state.settings
    cap = (
        settings.daily_conversations_guest
        if user.is_anonymous
        else settings.daily_conversations_registered
    )
    try:
        with database.connection() as conn:
            # At most cap new conversations a UTC day (TD-019), counted under the user's lock.
            reserve_daily_row(conn, user_id=user.id, kind="conversations", cap=cap)
            conversation_id = create_conversation(
                conn,
                user_id=user.id,
                dataset_id=body.dataset_id,
                title=body.title,
                is_guest=user.is_anonymous,
            )
            info = (
                get_conversation_info(conn, user_id=user.id, conversation_id=conversation_id)
                if conversation_id is not None
                else None
            )
    except pg_errors.ForeignKeyViolation as exc:  # the account was purged meanwhile
        raise UnauthorizedError from exc
    if conversation_id is None or info is None:
        raise NotFoundError
    return ConversationResponse(
        id=conversation_id, dataset_id=body.dataset_id, title=info.title, created_at=info.created_at
    )


@router.patch(
    "/{conversation_id}",
    responses={
        **_NOT_FOUND,
        422: {"model": ErrorResponse, "description": "Invalid request"},
    },
)
def rename(
    user: CurrentUser, request: Request, conversation_id: UUID, body: UpdateConversationRequest
) -> ConversationResponse:
    database: Database = request.app.state.database
    with database.connection() as conn:
        row = rename_conversation(
            conn, user_id=user.id, conversation_id=conversation_id, title=body.title
        )
    if row is None:
        raise NotFoundError
    return ConversationResponse(
        id=row.id, dataset_id=row.dataset_id, title=row.title, created_at=row.created_at
    )


@router.delete("/{conversation_id}", status_code=204, responses=_NOT_FOUND)
def delete(user: CurrentUser, request: Request, conversation_id: UUID) -> Response:
    database: Database = request.app.state.database
    with database.connection() as conn:
        deleted = delete_conversation(conn, user_id=user.id, conversation_id=conversation_id)
    if not deleted:
        raise NotFoundError
    return Response(status_code=204)


def _begin(
    user: CurrentUser, request: Request, conversation_id: UUID, body: AskRequest
) -> tuple[dict[str, Any] | None, Job | None, Deadline]:
    """Claim the question: its saved answer, or its running job; and the question's clock."""
    runner: QuestionRunner = request.app.state.question_runner
    runner.check_open()
    settings: Settings = request.app.state.settings
    deadline = Deadline(settings.question_deadline_s)  # starts at the claim (TD-041)
    req = QuestionRequest(
        user_id=user.id,
        is_guest=user.is_anonymous,
        conversation_id=conversation_id,
        client_message_id=body.client_message_id,
        content=body.content,
    )
    claimed = runner.store.claim(req, runner.slots)
    if claimed.kind == "answered":
        return claimed.answer, None, deadline
    assert claimed.claim is not None and claimed.dataset_id is not None  # noqa: S101
    state = request.app.state
    deps = Deps(
        settings=settings,
        database=state.database,
        storage=state.storage,
        frames=state.frame_cache,
        store=runner.store,
        client=state.claude_client,
    )
    job = runner.start(QuestionJob(req, claimed.claim, claimed.dataset_id, deadline), deps)
    return None, job, deadline


def _wait_left(settings: Settings, deadline: Deadline) -> float:
    return settings.question_wait_s - deadline.elapsed()


@router.post(
    "/{conversation_id}/messages", response_model=QuestionResponse, responses=_QUESTION_ERRORS
)
def ask(
    user: CurrentUser, request: Request, conversation_id: UUID, body: AskRequest
) -> JSONResponse:
    saved, job, deadline = _begin(user, request, conversation_id, body)
    if saved is not None:
        return JSONResponse(saved)
    assert job is not None  # noqa: S101
    outcome = job.wait(_wait_left(request.app.state.settings, deadline))
    if outcome is None:  # still running at the wait limit: it goes on and saves the answer
        raise QuestionInProgressError
    if outcome.error is not None:
        raise outcome.error
    return JSONResponse(outcome.response)


@router.post(
    "/{conversation_id}/messages/stream",
    response_class=StreamingResponse,
    responses={
        **_QUESTION_ERRORS,
        200: {
            "model": StreamEventDoc,
            "content": {
                "text/event-stream": {"schema": {"$ref": "#/components/schemas/StreamEventDoc"}}
            },
            "description": "text/event-stream: stage events, then one result or error event; "
            "each data line is one of these JSON objects; comment lines are heartbeats",
        },
    },
)
def ask_stream(
    user: CurrentUser, request: Request, conversation_id: UUID, body: AskRequest
) -> StreamingResponse:
    saved, job, deadline = _begin(user, request, conversation_id, body)
    settings: Settings = request.app.state.settings
    if job is None:
        assert saved is not None  # noqa: S101 - no job means a saved answer
        events = sse.answered(saved)
    else:
        wait_s = _wait_left(settings, deadline)
        events = sse.follow(job, heartbeat_s=settings.sse_heartbeat_s, wait_s=wait_s)
    return StreamingResponse(events, media_type="text/event-stream", headers=sse.HEADERS)
