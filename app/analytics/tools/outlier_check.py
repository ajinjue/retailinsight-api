"""outlier_check: unusual periods or categories by the IQR rule (k = 1.5).

The metric is aggregated per period (grain; periods with rows only) or per category
(dimension; missing categories excluded). Q1 and Q3 use linear interpolation (pandas' default);
values below Q1 - 1.5 x IQR or above Q3 + 1.5 x IQR are flagged. Fewer than MIN_VALUES values
flag nothing and add a too_few_values warning. The rule needs numbers: min or max of a date
column is refused (422); count works on any column.
"""

from __future__ import annotations

from time import perf_counter
from typing import Any, Literal

import pandas as pd
from pydantic import Field, model_validator

from app.analytics.charts import ResultShape, choose_chart
from app.analytics.contract import MAX_RESULT_ROWS, ToolContext, ToolResult, ToolWarning
from app.analytics.params import (
    DateRange,
    Filters,
    Metric,
    ParameterError,
    StrictParams,
    calendar_dates,
    quoted,
)
from app.analytics.tools._common import (
    DATE_TYPES,
    Outcome,
    build_result,
    dimension_column,
    grouped,
    metric_column,
    metric_fields,
    records,
    scope,
    values_of,
)
from app.analytics.tools.time_series_summary import Grain, period_starts

NAME = "outlier_check"
DESCRIPTION = (
    "Find unusual periods (grain) or categories (dimension) for a metric with the IQR rule "
    "(k = 1.5): values outside Q1 - 1.5 x IQR to Q3 + 1.5 x IQR are flagged, with the bounds."
)
K = 1.5
MIN_VALUES = 4


class OutlierCheckParams(StrictParams):
    metric: Metric
    grain: Grain | None = None
    dimension: str | None = Field(default=None, min_length=1, max_length=200)
    method: Literal["iqr"] = "iqr"
    filters: Filters = []
    date_range: DateRange | None = None

    @model_validator(mode="after")
    def _grain_or_dimension(self) -> OutlierCheckParams:
        if (self.grain is None) == (self.dimension is None):
            raise ValueError("give either grain or dimension")
        return self


def bounds(values: pd.Series) -> dict[str, Any]:
    q1, q3 = (float(q) for q in values.astype(float).quantile([0.25, 0.75]))
    spread = q3 - q1
    return {"q1": q1, "q3": q3, "iqr": spread, "lower": q1 - K * spread, "upper": q3 + K * spread}


def run(params: OutlierCheckParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    if column.inferred_type in DATE_TYPES and params.metric.agg in ("min", "max"):
        raise ParameterError(
            f"Invalid parameters: column {quoted(column.column_name)} is "
            f"{column.inferred_type}, so outlier_check cannot use {params.metric.agg}; it needs "
            "a numeric metric or a count."
        )
    rows = scope(ctx, params.filters, params.date_range, need_dates=params.grain is not None)
    frame = rows.frame
    if params.grain is not None:
        assert rows.date_range is not None  # noqa: S101 - need_dates resolves a range or raises
        keys = period_starts(calendar_dates(frame[rows.date_range.column]), params.grain)
        grouping: dict[str, Any] = {"grain": params.grain}
    else:
        keys = frame[dimension_column(ctx, params.dimension or "").column_name]
        grouping = {"dimension": params.dimension}
    table = grouped(frame, values_of(frame, column), keys, params.metric.agg)
    table = table[table["key"].notna() & table["value"].notna()]
    if params.grain is not None:
        table = table.sort_values("key", kind="stable")
    warnings = list(rows.warnings)
    limits: dict[str, Any] | None = None
    table = table.assign(outlier=False, direction=None)
    if len(table) < MIN_VALUES:
        warnings.append(ToolWarning(code="too_few_values", count=len(table)))
    else:
        limits = bounds(table["value"])
        values = table["value"].astype(float)
        table["direction"] = [
            "high" if v > limits["upper"] else "low" if v < limits["lower"] else None
            for v in values
        ]
        table["outlier"] = table["direction"].notna()
    flagged = table[table["outlier"]].drop(columns="outlier")
    checked = len(table)
    if checked > MAX_RESULT_ROWS:
        table = table.head(MAX_RESULT_ROWS)
        warnings.append(ToolWarning(code="truncated", count=checked))
    shape: ResultShape = "time_series" if params.grain is not None else "categories"
    out = Outcome(
        data={
            "bounds": limits,
            "k": K,
            "flagged": records(flagged),
            "values": records(table.drop(columns="direction")),
            "values_checked": checked,
        },
        rows_used=len(frame),
        chart=choose_chart(shape, categories=checked, x="key", y="value"),
        grouping=grouping,
        date_range=rows.date_range,
        **metric_fields(params, column),
        warnings=warnings,
    )
    return build_result(NAME, ctx, started, out)
