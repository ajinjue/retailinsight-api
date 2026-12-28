"""A saved answer's table as a CSV file (GET /api/runs/{run_id}/export.csv, Phase 6 step 1).

The export holds the table the website shows (app/presentation/table_export.py), from the
saved answer, with raw values (numbers machine-readable, units in the headings). The saved
answer keeps at most TABLE_ROWS table rows; when the answer showed fewer rows than its table
had (table_rows_total), the export rebuilds the whole table by running the same tool again,
without Claude, on the version the answer was given from:
- the run's own parameters and dataset version (not the dataset's current version), the
  frame through the shared cache, relative periods anchored as the answer was (the saved
  result's date_range.anchor: "today" re-runs on the day the question was asked, its
  anchor_date, so an export never moves with the real date; "data", for answers saved before
  2026-12-28, on that version's last date), and the locale and currency the answer was shown
  in;
- up to the tool's own limit (MAX_RESULT_ROWS, 1,000 rows);
- its first rows must equal the saved ones exactly (compared as display strings), and its
  row count table_rows_total;
  otherwise the tool, the column types or the profile's time zone changed, and the export is
  refused (ExportChangedError, 409) rather than a different table.
The file starts with provenance lines (table_export.provenance_lines: dataset and version,
measure, period, filters, rows used, when it was calculated, the app's notes and caveats,
and a note when the tool's 1,000-row limit cut the table), then an empty line and the table.
A single-number answer (KPI card) exports a one-row table (table_export.kpi_table, owner
decision, step 6.2). A clarification, an "unsupported" reply, an empty result and an answer
with neither table nor KPI answer 404 NO_TABLE_MESSAGE.
A re-run counts no daily question and writes nothing. At most RERUN_SLOTS run at once per
server instance; another gets 503 with Retry-After, like a full question server.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from pydantic import ValidationError

from app.analytics.contract import ToolContext
from app.analytics.params import DatasetContext, ParameterError
from app.analytics.registry import validate_arguments
from app.db import Database
from app.db.repositories.datasets import get_readable_version
from app.db.repositories.feedback import AnsweredRun, get_answered_run
from app.errors import ExportChangedError, NotFoundError, ServiceUnavailableError
from app.frames import FrameCache, load_version
from app.presentation.derived import derivations_of
from app.presentation.format import present
from app.presentation.table_export import (
    HeadedTable,
    kpi_table,
    provenance_lines,
    shown_table,
    to_csv,
    uses_display_table,
)
from app.presentation.templates import app_caveats
from app.questions.slots import SlotPool
from app.schemas.analysis import PresentedResult
from app.schemas.conversations import QuestionResponse
from app.storage import StorageClient

logger = logging.getLogger(__name__)

RERUN_SLOTS = 2
RERUN_RETRY_AFTER_S = 5
NO_TABLE_MESSAGE = "This answer has no table to export."
ANSWER_GONE_MESSAGE = "This answer is no longer available."
BUSY_MESSAGE = "Too many exports are being prepared right now. Please try again in a moment."


@dataclass(frozen=True)
class CsvExport:
    content: bytes
    filename: str
    rows_shown: int  # rows the answer shows on screen
    rows_total: int  # rows in the file


@dataclass(frozen=True)
class ExportSources:
    database: Database
    storage: StorageClient
    cache: FrameCache
    slots: SlotPool


def build_export(sources: ExportSources, *, user_id: UUID, run_id: UUID) -> CsvExport:
    """The CSV of the user's answer; NotFoundError when the run does not qualify or its
    answer has no table, ExportChangedError when a capped table cannot be rebuilt as shown."""
    with sources.database.connection() as conn:
        run = get_answered_run(conn, user_id=user_id, run_id=run_id)
        version = (
            get_readable_version(conn, user_id=user_id, version_id=run.version_id)
            if run is not None
            else None
        )
    if run is None or version is None:
        raise NotFoundError
    try:
        answer = QuestionResponse.model_validate(run.answer_json)
    except ValidationError:
        raise NotFoundError(ANSWER_GONE_MESSAGE) from None
    result = answer.result
    if result is None:
        raise NotFoundError(NO_TABLE_MESSAGE)
    preface = provenance_lines(
        result,
        dataset_name=version.name,
        version_no=version.version_no,
        notes=[*result.display.derived_notes, *app_caveats(result)],
    )
    filename = _filename(result.tool_name, result.executed_at)
    shown = shown_table(result)
    if shown is None:
        kpi = kpi_table(result)  # a single-number answer: one row (owner decision, step 6.2)
        if kpi is None:
            raise NotFoundError(NO_TABLE_MESSAGE)
        return CsvExport(
            content=to_csv(kpi, preface), filename=filename, rows_shown=1, rows_total=1
        )
    rows_shown = len(shown.rows)
    saved = result.display.table
    total = answer.table_rows_total
    capped = (
        uses_display_table(result)
        and saved is not None
        and total is not None
        and total > len(saved.rows)
    )
    table = (
        _rerun(sources, user_id=user_id, run=run, saved=result, total=total or 0)
        if capped
        else shown_table(result, raw=True)
    )
    if table is None:  # pragma: no cover - the shown table above is there
        raise NotFoundError(NO_TABLE_MESSAGE)
    return CsvExport(
        content=to_csv(table, preface),
        filename=filename,
        rows_shown=rows_shown,
        rows_total=len(table.rows),
    )


def _filename(tool_name: str, executed_at: datetime) -> str:
    day = executed_at.astimezone(UTC).date().isoformat()
    safe = "".join(ch if ch.isascii() and (ch.isalnum() or ch == "_") else "-" for ch in tool_name)
    return f"retailinsight-{safe.replace('_', '-')}-{day}.csv"


def _rerun(
    sources: ExportSources,
    *,
    user_id: UUID,
    run: AnsweredRun,
    saved: PresentedResult,
    total: int,
) -> HeadedTable:
    if not sources.slots.try_acquire():
        raise ServiceUnavailableError(
            BUSY_MESSAGE,
            retry_after=RERUN_RETRY_AFTER_S,
            headers={"Retry-After": str(RERUN_RETRY_AFTER_S)},
        )
    try:
        presented = _present_again(sources, user_id=user_id, run=run, saved=saved)
    finally:
        sources.slots.release()
    again = presented.display.table
    expected = saved.display.table
    assert expected is not None  # noqa: S101 - the caller checked it
    if (
        again is None
        or again.columns != expected.columns
        or len(again.rows) != total
        or again.rows[: len(expected.rows)] != expected.rows
    ):
        logger.warning(
            "export re-run differs from the saved answer",
            extra={"fields": {"tool": run.tool_name}},
        )
        raise ExportChangedError
    table = shown_table(presented, raw=True)
    if table is None:  # pragma: no cover - the display table above is there
        raise ExportChangedError
    return table


def _present_again(
    sources: ExportSources, *, user_id: UUID, run: AnsweredRun, saved: PresentedResult
) -> PresentedResult:
    """The run's tool on the run's version, shown in the answer's locale and currency."""
    try:
        spec, params = validate_arguments(run.tool_name, run.parameters)
    except ParameterError as exc:
        raise ExportChangedError from exc
    loaded = load_version(
        database=sources.database,
        storage=sources.storage,
        cache=sources.cache,
        user_id=user_id,
        version_id=run.version_id,
    )
    asked = saved.date_range
    pinned = asked is not None and asked.anchor == "today"
    if pinned and (asked is None or asked.anchor_date is None):
        # Asked on an unknown day: never re-run on today's date (security review L2).
        raise ExportChangedError
    ctx = ToolContext(
        DatasetContext(columns=loaded.columns, frame=loaded.frame),
        dataset_id=loaded.version.dataset_id,
        version_id=loaded.version.version_id,
        time_zone=loaded.business.time_zone,
        anchor="today" if pinned else "data",
        today=asked.anchor_date if pinned and asked is not None else None,
    )
    try:
        result = spec.run(params, ctx)
    except ParameterError as exc:  # the data no longer allows these parameters
        raise ExportChangedError from exc
    types = {c.column_name: c.inferred_type for c in loaded.columns}
    return present(
        result,
        saved.display.locale,
        saved.display.currency,
        types,
        derivations_of(loaded.columns),
    )
