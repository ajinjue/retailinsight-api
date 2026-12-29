"""Ratings and CSV export of an answer, by its analysis_run_id (Phase 6 step 1).

PUT    /api/runs/{run_id}/feedback    rate the answer (1 or -1) with an optional comment; the
                                      latest rating replaces the earlier one
DELETE /api/runs/{run_id}/feedback    remove the rating (none to remove is fine)
GET    /api/runs/{run_id}/export.csv  the table the answer shows (one row for a single number),
                                      after provenance lines, as a CSV file with raw values

Only the user's own answers qualify, guests included: the run has a saved answer and its
conversation and dataset version links are set (TD-047). Another user's run, a run from POST
/analyze and a run detached by a delete answer 404 like a missing one. The website reads the
user's own ratings through Supabase (answer_feedback select policy), so there is no GET.
Comments are never logged. Neither route counts a daily question.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from psycopg import errors as pg_errors

from app.auth import CurrentUser
from app.db import Database
from app.db.repositories.feedback import delete_rating, save_rating
from app.errors import NotFoundError, UnauthorizedError
from app.questions.export import ExportSources, build_export
from app.ratelimit import limit_writes
from app.schemas.errors import ErrorResponse
from app.schemas.feedback import FeedbackRequest, FeedbackResponse

# app/upload_limit.py caps the rating body before FastAPI parses it (a 500-character comment
# is at most 2,000 bytes of UTF-8, plus the JSON around it).
FEEDBACK_PATH = re.compile(r"/api/runs/[^/]+/feedback")
MAX_FEEDBACK_BODY = 4 * 1024
ROWS_SHOWN_HEADER = "X-Rows-Shown"
ROWS_TOTAL_HEADER = "X-Rows-Total"

router = APIRouter(prefix="/runs", tags=["answers"])

_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Missing, not the user's, or without an answer"}
}


@router.put(
    "/{run_id}/feedback",
    dependencies=[Depends(limit_writes)],  # creates rows (TD-019)
    responses={**_NOT_FOUND, 422: {"model": ErrorResponse, "description": "Invalid rating"}},
)
def rate(
    user: CurrentUser, request: Request, run_id: UUID, body: FeedbackRequest
) -> FeedbackResponse:
    database: Database = request.app.state.database
    try:
        with database.connection() as conn:
            saved = save_rating(
                conn, user_id=user.id, run_id=run_id, rating=body.rating, comment=body.comment
            )
    except pg_errors.ForeignKeyViolation as exc:  # the account was purged meanwhile
        raise UnauthorizedError from exc
    # A deadlock with the guest purge (it locks the user row, then their conversations, ratings
    # and runs; a first rating's foreign key checks lock the run and then need the user row;
    # migration 002) is an OperationalError: the pool rolls the rating back and answers 503
    # (app/db/pool.py), and the rating can simply be sent again.
    if saved is None:
        raise NotFoundError
    return FeedbackResponse(rating=1 if saved.rating > 0 else -1, comment=saved.comment)


@router.delete("/{run_id}/feedback", status_code=204, responses=_NOT_FOUND)
def unrate(user: CurrentUser, request: Request, run_id: UUID) -> Response:
    database: Database = request.app.state.database
    with database.connection() as conn:
        found = delete_rating(conn, user_id=user.id, run_id=run_id)
    if not found:
        raise NotFoundError
    return Response(status_code=204)


@router.get(
    "/{run_id}/export.csv",
    response_class=Response,
    responses={
        200: {
            "content": {"text/csv": {"schema": {"type": "string"}}},
            "description": (
                "Provenance lines first (one cell each: dataset and version, measure,"
                " grouping, period, filters, rows used, calculation time, the app's notes"
                " and caveats, and a note when the 1,000-row limit cut the table), an empty"
                " line, then the table the answer shows: its rows, columns and headings (with"
                ' each numeric column\'s unit, such as "Value (CAD)" or "Change (%)"), raw'
                " numbers (dot decimal, no grouping or currency sign, percentages in percent"
                " units), ISO dates. A single-number answer is one row (Measure, then the"
                " value, or both periods and the change). UTF-8 with a BOM. X-Rows-Shown:"
                " rows on screen; X-Rows-Total: rows in the file (more when the answer showed"
                " the first rows)."
            ),
        },
        **_NOT_FOUND,
        409: {
            "model": ErrorResponse,
            "description": "The full table can no longer be rebuilt as the answer showed it",
        },
    },
)
def export_csv(user: CurrentUser, request: Request, run_id: UUID) -> Response:
    state = request.app.state
    export = build_export(
        ExportSources(
            database=state.database,
            storage=state.storage,
            cache=state.frame_cache,
            slots=state.export_slots,
        ),
        user_id=user.id,
        run_id=run_id,
    )
    return Response(
        content=export.content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{export.filename}"',
            ROWS_SHOWN_HEADER: str(export.rows_shown),
            ROWS_TOTAL_HEADER: str(export.rows_total),
            "Cache-Control": "no-store",
        },
    )
