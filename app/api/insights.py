"""Saved insights (FR-21, Build Guide step 6.2).

POST   /api/insights        save one of the user's answers (analysis_run_id, title, note)
PATCH  /api/insights/{id}   change the title, the note or pinned
DELETE /api/insights/{id}   delete the insight

Owner only, guests included (a guest saves insights from their answers on the demo data).
Another user's insight or answer, a missing one, an answer that is a clarifying question or
an "unsupported" reply, a run from POST /analyze and a run detached by a delete all answer 404.
Saving an answer that is already saved returns the existing insight unchanged with 200 (a
double-click saves once); the first save answers 201. The website lists insights by reading
public.saved_insights through Supabase (own rows only). Titles and notes are never logged.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from psycopg import errors as pg_errors

from app.auth import CurrentUser
from app.db import Database
from app.db.repositories.insights import (
    Insight,
    InsightUpdate,
    delete_insight,
    save_insight,
    update_insight,
)
from app.errors import NotFoundError, UnauthorizedError
from app.ratelimit import limit_writes
from app.schemas.errors import ErrorResponse
from app.schemas.insights import CreateInsightRequest, InsightResponse, UpdateInsightRequest

# app/upload_limit.py caps POST and PATCH bodies before FastAPI parses them. The largest valid
# body (a 120-character title and a 1,000-character note, every character a 12-byte escaped
# surrogate pair) is about 13.5 KB.
INSIGHTS_PATH = re.compile(r"/api/insights(?:/[^/]+)?")
MAX_INSIGHT_BODY = 16 * 1024

router = APIRouter(prefix="/insights", tags=["insights"])

_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Missing or not the user's"}
}
_INVALID: dict[int | str, dict[str, Any]] = {
    422: {"model": ErrorResponse, "description": "Invalid request"}
}


def _response(insight: Insight) -> InsightResponse:
    return InsightResponse(
        id=insight.id,
        analysis_run_id=insight.analysis_run_id,
        conversation_id=insight.conversation_id,
        dataset_id=insight.dataset_id,
        title=insight.title,
        note=insight.note,
        pinned=insight.pinned,
        created_at=insight.created_at,
    )


@router.post(
    "",
    status_code=201,
    response_model=InsightResponse,
    dependencies=[Depends(limit_writes)],  # creates rows (TD-019)
    responses={
        200: {"model": InsightResponse, "description": "Already saved: the existing insight"},
        **_NOT_FOUND,
        **_INVALID,
    },
)
def create(user: CurrentUser, request: Request, body: CreateInsightRequest) -> Response:
    database: Database = request.app.state.database
    try:
        with database.connection() as conn:
            saved = save_insight(
                conn,
                user_id=user.id,
                run_id=body.analysis_run_id,
                title=body.title,
                note=body.note,
            )
    except pg_errors.ForeignKeyViolation as exc:  # the account was purged meanwhile
        raise UnauthorizedError from exc
    if saved is None:
        raise NotFoundError
    insight, created = saved
    return JSONResponse(
        status_code=201 if created else 200,
        content=_response(insight).model_dump(mode="json"),
    )


@router.patch("/{insight_id}", responses={**_NOT_FOUND, **_INVALID})
def edit(
    user: CurrentUser, request: Request, insight_id: UUID, body: UpdateInsightRequest
) -> InsightResponse:
    database: Database = request.app.state.database
    update = InsightUpdate(
        fields=frozenset(body.model_fields_set),
        title=body.title,
        note=body.note,
        pinned=body.pinned,
    )
    with database.connection() as conn:
        insight = update_insight(conn, user_id=user.id, insight_id=insight_id, update=update)
    if insight is None:
        raise NotFoundError
    return _response(insight)


@router.delete("/{insight_id}", status_code=204, responses=_NOT_FOUND)
def remove(user: CurrentUser, request: Request, insight_id: UUID) -> Response:
    database: Database = request.app.state.database
    with database.connection() as conn:
        found = delete_insight(conn, user_id=user.id, insight_id=insight_id)
    if not found:
        raise NotFoundError
    return Response(status_code=204)
