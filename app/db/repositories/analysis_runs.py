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
from functools import partial
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

RunStatus = Literal["success", "failed", "clarification", "unsupported"]

_strict_dumps = partial(json.dumps, allow_nan=False, ensure_ascii=False)

_INSERT_RUN_SQL = (
    "insert into public.analysis_runs"
    " (conversation_id, user_id, dataset_version_id, tool_name, parameters_json, result_json,"
    " chart_spec_json, status, tool_ms)"
    " select %s::uuid, %s::uuid, v.id, %s::text, %s::jsonb, %s::jsonb, %s::jsonb, %s::text,"
    " %s::int"
    " from public.dataset_versions v"
    " join public.datasets d on d.id = v.dataset_id"
    " where v.id = %s and v.status = 'ready' and (d.user_id = %s or d.is_demo)"
    " and (%s::uuid is null or exists (select 1 from public.conversations c"
    " where c.id = %s::uuid and c.user_id = %s and c.dataset_id = v.dataset_id))"
    " returning id"
)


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


def _jsonb(value: dict[str, Any] | None) -> Jsonb | None:
    return None if value is None else Jsonb(value, dumps=_strict_dumps)


def insert_analysis_run(
    conn: psycopg.Connection, *, user_id: UUID, run: NewAnalysisRun
) -> UUID | None:
    """The new run's id, or None when the version or conversation fails the access checks."""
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
