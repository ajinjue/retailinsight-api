"""Request and response models of POST /api/datasets/{id}/analyze (PRD 11.6).

The response is the tool result contract (PRD 10.7) with display strings added by
app/presentation/format.py: raw values stay in data, and the strings users or the LLM see are
in display. The chart spec gains the business locale and currency so the frontend formats axis
ticks the same way.
"""

from __future__ import annotations

import json
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.analytics.charts import ChartSpec
from app.analytics.contract import ToolResult, Unit

BusinessLocale = Literal["en-CA", "fr-CA", "en-US", "en-GB"]  # business_profiles.locale check
MAX_PARAMS_CHARS = 16_000  # parameters are stored with the run; real ones are far smaller
MAX_PARAMS_DEPTH = 32  # real parameters nest 4 deep (params > filters > filter > value list)


class AnalyzeRequest(BaseModel):
    """One allowlisted tool and its explicit parameters (validated by the tool registry)."""

    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("params")
    @classmethod
    def _bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        # Depth first, without recursion: json.dumps would hit the interpreter's recursion
        # limit, which differs between platforms, before the size check could answer.
        if _nesting_exceeds(value, MAX_PARAMS_DEPTH):
            raise ValueError("parameters are nested too deeply")
        if len(json.dumps(value, ensure_ascii=False, default=str)) > MAX_PARAMS_CHARS:
            raise ValueError("parameters are too large")
        return value


def _nesting_exceeds(value: Any, limit: int) -> bool:
    """Whether dicts and lists nest deeper than limit (the top-level dict is depth 1)."""
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, dict):
            children: Any = item.values()
        elif isinstance(item, list | tuple):
            children = item
        else:
            continue
        if depth > limit:
            return True
        stack.extend((child, depth + 1) for child in children)
    return False


class PresentedChartSpec(ChartSpec):
    locale: BusinessLocale
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    unit: Unit | None = None


class DisplayTable(BaseModel):
    """The result's main rows as display strings; columns name the keys of the data rows."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    columns: list[str]
    rows: list[list[str]]


class KpiDisplay(BaseModel):
    """KPI card text: the value, and for a comparison the change and both periods."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str
    change: str | None = None
    pct_change: str | None = None
    percent: str | None = None
    period: str | None = None
    base_period: str | None = None


class ResultDisplay(BaseModel):
    """Display strings for the business locale; None values are shown as a dash."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    locale: BusinessLocale
    currency: str
    values: dict[str, str]  # scalar values of data by dotted path, e.g. "period_a.value"
    table: DisplayTable | None = None
    kpi: KpiDisplay | None = None
    point_labels: list[str] = []  # one per chart point, in data row order
    date_range: str | None = None
    # The group of rows whose grouping value is missing ("(no category)"; key null in data).
    blank_label: str | None = None
    # One sentence for "How this was calculated", under "Rows used", when some rows have no
    # date: "Includes 60 rows without a date." or "60 rows without a date are left out."
    undated_note: str | None = None
    # For "How this was calculated": one sentence per column Enrich derived that the result
    # used ("day_of_week: the day of the week of transaction_date, Monday to Sunday.").
    derived_notes: list[str] = []


class PresentedResult(ToolResult):
    chart_spec: PresentedChartSpec
    display: ResultDisplay


class AnalyzeResponse(PresentedResult):
    analysis_run_id: UUID
