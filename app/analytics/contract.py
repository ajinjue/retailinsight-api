"""The tool result contract (PRD 10.7) and the context every tool runs in.

Tools return raw values only; display strings are added later by app/presentation, so
formatting never affects the answer key or the behaviour fingerprints. Every value passes
through json_safe: NaN and infinite numbers become null and numpy scalars plain Python.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Literal
from uuid import UUID

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, model_validator

from app.analytics.charts import ChartSpec
from app.analytics.params import (
    AnchorMode,
    DatasetContext,
    Filter,
    Metric,
    ParamWarning,
    ResolvedDateRange,
)

MAX_RESULT_ROWS = 1_000  # PRD 10.4: display and CSV export; the LLM sees at most 50
MAX_TEXT = 200  # characters of a data value inside a result (examples, categories)

WarningCode = Literal[
    "partial_period",
    "empty_period",
    "unknown_time_zone",
    "zero_base",
    "not_causation",
    "constant_values",
    "too_few_values",
    "truncated",
    "missing_values",
    "undated_rows",
    "derived_blank",
]
Unit = Literal["currency", "count", "ratio", "percent"]
_CURRENCY_ROLES = frozenset({"revenue", "net_revenue", "unit_price", "discount", "cost", "profit"})


class ToolWarning(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: WarningCode
    column: str | None = None
    count: int | None = None
    start: date | None = None
    end: date | None = None
    time_zone: str | None = None
    # undated_rows: whether the rows without a date are in the result (no period asked) or
    # left out (a period was asked, or the tool needs dates).
    included: bool | None = None
    # derived_blank: why the rows were left out, by input column (or zero_quantity,
    # opposite_signs); a row may count under several.
    reasons: dict[str, int] | None = None


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok", "empty"]
    tool_name: str
    dataset_id: UUID | None
    dataset_version_id: UUID | None
    metric: Metric | None = None
    filters: list[Filter] = []
    grouping: dict[str, Any] | None = None
    date_range: ResolvedDateRange | None = None
    anchor_date: date | None = None
    data: Any
    row_count_used: int
    unit: Unit | None = None
    warnings: list[ToolWarning] = []
    chart_spec: ChartSpec
    executed_at: datetime
    duration_ms: int

    @model_validator(mode="after")
    def _no_nan(self) -> ToolResult:
        if _has_non_finite(self.data):
            raise ValueError("result data must not contain NaN or infinite values")
        return self


@dataclass(frozen=True)
class ToolContext:
    """The dataset a tool runs on and how relative dates are anchored (no I/O happens here)."""

    data: DatasetContext
    dataset_id: UUID | None = None
    version_id: UUID | None = None
    time_zone: str | None = None
    anchor: AnchorMode = "data"
    now: datetime | None = None  # tests pin the clock; executed_at and "today" use it
    # anchor="today" only: the day relative periods count from, instead of now's date (a CSV
    # export re-runs a saved answer on the day it was asked).
    today: date | None = None

    @property
    def frame(self) -> pd.DataFrame:
        return self.data.frame

    def clock(self) -> datetime:
        return self.now or datetime.now(UTC)


def _has_non_finite(value: Any) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_has_non_finite(v) for v in value.values())
    if isinstance(value, list | tuple):
        return any(_has_non_finite(v) for v in value)
    return False


def _scalar(value: Any) -> Any:
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, bool | int):
        return value
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if isinstance(value, datetime):
        midnight = value.time() == datetime.min.time() and value.tzinfo is None
        return value.date().isoformat() if midnight else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:MAX_TEXT]


def json_safe(value: Any) -> Any:
    """Plain JSON values: NaN, infinity and missing markers become None; text is capped."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [json_safe(v) for v in value]
    return _scalar(value)


def unit_for(role: str | None, agg: str | None) -> Unit | None:
    if agg in ("count", "count_distinct") or role == "quantity":
        return "count"
    if role in _CURRENCY_ROLES:
        return "currency"
    if role == "margin":
        return "ratio"
    return None


def param_warnings(warnings: list[ParamWarning]) -> list[ToolWarning]:
    return [ToolWarning(**w.model_dump()) for w in warnings]
