"""POST /api/datasets/{id}/analyze: run one allowlisted tool with explicit parameters (PRD 11.6).

Used by the suggested-analysis buttons and for testing; no LLM is involved, so it does not
count against the daily question cap (PRD 14 caps questions and uploads). Reading is allowed
for the owner and for demo datasets, guests included. A dataset the user may not read answers
404 like a missing one; the access check runs before the frame cache is consulted.

Every run that reaches a tool is recorded as an analysis_run (conversation_id null) through the
access-checked insert of TD-009: success with the raw result, or failed when the tool refuses
its parameters (422) or fails unexpectedly. A period wholly outside the data is such a 422
(TD-057): its message names the period and the dates the data covers, in the business locale.
Arguments that fail validation, or name a tool that is not in the registry, never reach a tool
and are not recorded.
"""

from __future__ import annotations

import logging
import re
from time import perf_counter
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from app.analytics.contract import ToolContext
from app.analytics.params import DatasetContext, PeriodOutsideDataError, StaleColumnError
from app.analytics.registry import validate_arguments
from app.auth import CurrentUser
from app.config import Settings
from app.db import Database
from app.db.repositories.analysis_runs import NewAnalysisRun, insert_analysis_run, stored_result
from app.db.repositories.daily_rows import check_daily_rows, reserve_daily_row
from app.errors import InvalidParametersError, NotFoundError
from app.frames import FrameCache, load_dataset
from app.preparation.enrich.place import resolve
from app.preparation.enrich.registry import stale_columns
from app.presentation.calendar_notes import stale_text
from app.presentation.derived import derivations_of
from app.presentation.format import present
from app.presentation.templates import outside_data_text
from app.ratelimit import limit_writes
from app.schemas.analysis import AnalyzeRequest, AnalyzeResponse
from app.schemas.errors import ErrorResponse
from app.storage import StorageClient

logger = logging.getLogger(__name__)

# The JSON body is capped by app/upload_limit.py before FastAPI parses it (the request model's
# own limit, MAX_PARAMS_CHARS, only runs after parsing).
ANALYZE_PATH = re.compile(r"/api/datasets/[^/]+/analyze")
MAX_JSON_BODY = 64 * 1024

router = APIRouter(
    prefix="/datasets",
    tags=["analysis"],
    responses={422: {"model": ErrorResponse, "description": "Unknown tool or invalid parameters"}},
)


def _record(database: Database, *, user_id: UUID, cap: int, run: NewAnalysisRun) -> UUID:
    with database.connection() as conn:
        # At most cap runs a UTC day (TD-019): counted and inserted under the user's lock.
        reserve_daily_row(conn, user_id=user_id, kind="runs", cap=cap)
        run_id = insert_analysis_run(conn, user_id=user_id, run=run)
    if run_id is None:  # the version was deleted (or lost its access) since it was loaded
        raise NotFoundError
    return run_id


def _elapsed_ms(started: float) -> int:
    return int((perf_counter() - started) * 1000)


@router.post(
    "/{dataset_id}/analyze",
    dependencies=[Depends(limit_writes)],  # creates rows (TD-019)
    responses={404: {"model": ErrorResponse, "description": "Missing, or not the user's dataset"}},
)
def analyze_dataset(
    user: CurrentUser, request: Request, dataset_id: UUID, body: AnalyzeRequest
) -> AnalyzeResponse:
    database: Database = request.app.state.database
    storage: StorageClient = request.app.state.storage
    cache: FrameCache = request.app.state.frame_cache
    settings: Settings = request.app.state.settings
    cap = settings.daily_runs_guest if user.is_anonymous else settings.daily_runs_registered
    spec, params = validate_arguments(body.tool, body.params)  # 422 before any I/O
    with database.connection() as conn:  # at the cap: refused before any work (TD-019)
        check_daily_rows(conn, user_id=user.id, kind="runs", cap=cap)
    loaded = load_dataset(
        database=database, storage=storage, cache=cache, user_id=user.id, dataset_id=dataset_id
    )
    version = loaded.version
    # A holiday column built for another place than the profile's is refused (422, in the
    # business locale), as in a question.
    stale = stale_columns(loaded.columns, resolve(loaded.business.country, loaded.business.region))
    ctx = ToolContext(
        DatasetContext(columns=loaded.columns, frame=loaded.frame, stale=stale),
        dataset_id=version.dataset_id,
        version_id=version.version_id,
        time_zone=loaded.business.time_zone,
    )
    parameters = params.model_dump(mode="json", exclude_none=True)
    started = perf_counter()
    try:
        result = spec.run(params, ctx)
    except Exception as exc:
        failed = NewAnalysisRun(
            version_id=version.version_id,
            tool_name=spec.name,
            parameters=parameters,
            status="failed",
            tool_ms=_elapsed_ms(started),
        )
        try:
            _record(database, user_id=user.id, cap=cap, run=failed)
        except Exception:  # the tool's own error is the one the user gets
            logger.warning("could not record a failed analysis run", exc_info=True)
        if isinstance(exc, PeriodOutsideDataError):
            # TD-057: the 422 names the period and the dates the data covers, in the locale.
            reason, _ = outside_data_text(
                exc.periods, exc.data_start, exc.data_end, loaded.business.locale
            )
            raise InvalidParametersError(reason) from exc
        if isinstance(exc, StaleColumnError):
            reason, alternative = stale_text(exc.stale, loaded.business.locale)
            raise InvalidParametersError(f"{reason} {alternative}") from exc
        raise
    tool_ms = _elapsed_ms(started)
    if any(w.code == "unknown_time_zone" for w in result.warnings):
        # A handled fallback (CLAUDE.md: WARNING); the profile's value is untrusted text, so it
        # is not logged. The request id is added by the log formatter.
        logger.warning(
            "unknown business time zone; dates anchored in the fallback zone",
            extra={"fields": {"tool": spec.name}},
        )
    types = {c.column_name: c.inferred_type for c in loaded.columns}
    presented = present(
        result,
        loaded.business.locale,
        loaded.business.currency,
        types,
        derivations_of(loaded.columns),
    )
    success = NewAnalysisRun(
        version_id=version.version_id,
        tool_name=spec.name,
        parameters=parameters,
        status="success",
        result=stored_result(result),
        chart_spec=presented.chart_spec.model_dump(mode="json"),
        tool_ms=tool_ms,
    )
    run_id = _record(database, user_id=user.id, cap=cap, run=success)
    fields = {name: getattr(presented, name) for name in type(presented).model_fields}
    return AnalyzeResponse(**fields, analysis_run_id=run_id)
