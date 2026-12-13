"""Analysis runs (public.analysis_runs), always scoped to the verified user.

Every check runs inside the INSERT (insert ... select ... where exists), so a run is never
written for a version the user may not read (TD-009):

- the version is ready and belongs to the user's own dataset or to a demo dataset;
- with a conversation_id, the conversation is the user's and was started on the dataset the
  version belongs to. (The composite foreign key on (conversation_id, user_id) only checks the
  owner, not the dataset, and a null conversation_id skips it entirely.)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from app.analytics.contract import ToolResult

RunStatus = Literal["success", "failed", "clarification", "unsupported"]

# Each run stores its result; lists inside data keep at most this many items (the LLM sees at
# most 50 rows too). The full result is rebuilt from the version and the parameters when needed.
STORED_ROWS = 50

_strict_dumps = partial(json.dumps, allow_nan=False, ensure_ascii=False)

# The tool name of a question that failed before any allowlisted tool was chosen (API error,
# refusal, no tool call, cut-off reply, or a tool name Claude invented, which is never stored).
NO_TOOL = "no_tool"

_INSERT_RUN_SQL = (
    "insert into public.analysis_runs"
    " (conversation_id, user_id, dataset_version_id, tool_name, parameters_json, result_json,"
    " chart_spec_json, status, tool_ms, model, effort, prompt_version, input_tokens,"
    " output_tokens, est_cost_usd, llm_ms, validation_retries, grounding_passed,"
    " explanation_source)"
    " select %s::uuid, %s::uuid, v.id, %s::text, %s::jsonb, %s::jsonb, %s::jsonb, %s::text,"
    " %s::int, %s::text, %s::text, %s::text, %s::int, %s::int, %s::numeric, %s::int, %s::int,"
    " %s::boolean, %s::text"
    " from public.dataset_versions v"
    " join public.datasets d on d.id = v.dataset_id"
    " where v.id = %s and v.status = 'ready' and (d.user_id = %s or d.is_demo)"
    " and (%s::uuid is null or exists (select 1 from public.conversations c"
    " where c.id = %s::uuid and c.user_id = %s and c.dataset_id = v.dataset_id))"
    " returning id"
)


@dataclass(frozen=True)
class RunTelemetry:
    """LLM telemetry of a question (FR-29), summed over all its Claude calls."""

    model: str
    effort: str
    prompt_version: str
    input_tokens: int = 0
    output_tokens: int = 0
    est_cost_usd: Decimal | None = None
    llm_ms: int = 0
    validation_retries: int = 0
    grounding_passed: bool | None = None
    explanation_source: Literal["ai", "template"] | None = None


@dataclass(frozen=True)
class NewAnalysisRun:
    version_id: UUID
    tool_name: str
    parameters: dict[str, Any]
    status: RunStatus
    result: dict[str, Any] | None = None
    chart_spec: dict[str, Any] | None = None
    tool_ms: int | None = None
    conversation_id: UUID | None = None
    telemetry: RunTelemetry | None = None  # questions only; the analyze endpoint has none


def _jsonb(value: dict[str, Any] | None) -> Jsonb | None:
    return None if value is None else Jsonb(value, dumps=_strict_dumps)


def insert_analysis_run(
    conn: psycopg.Connection, *, user_id: UUID, run: NewAnalysisRun
) -> UUID | None:
    """The new run's id, or None when the version or conversation fails the access checks."""
    t = run.telemetry
    row = conn.execute(
        _INSERT_RUN_SQL,
        (
            run.conversation_id,
            user_id,
            run.tool_name,
            _jsonb(run.parameters),
            _jsonb(run.result),
            _jsonb(run.chart_spec),
            run.status,
            run.tool_ms,
            t.model if t else None,
            t.effort if t else None,
            t.prompt_version if t else None,
            t.input_tokens if t else None,
            t.output_tokens if t else None,
            t.est_cost_usd if t else None,
            t.llm_ms if t else None,
            t.validation_retries if t else 0,
            t.grounding_passed if t else None,
            t.explanation_source if t else None,
            run.version_id,
            user_id,
            run.conversation_id,
            run.conversation_id,
            user_id,
        ),
    ).fetchone()
    if row is None:
        return None
    run_id: UUID = row[0]
    return run_id


def stored_result(result: ToolResult) -> dict[str, Any]:
    """The raw, locale-free result as stored with a run, with bounded lists."""
    stored = result.model_dump(mode="json", exclude={"chart_spec"})
    data = stored.get("data")
    if isinstance(data, dict):
        long = [k for k, v in data.items() if isinstance(v, list) and len(v) > STORED_ROWS]
        for key in long:
            data[key] = data[key][:STORED_ROWS]
        if long:
            stored["stored_lists_truncated"] = sorted(long)
    return stored
