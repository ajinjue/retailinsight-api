"""compare_periods: a metric in period A against period B (the base).

change = value_a - value_b and pct_change = change / |value_b| * 100, so swapping the periods
negates the change. A zero base gives pct_change null with a zero_base warning. With a
dimension, the same comparison is made per category; a category without rows in one period
counts 0 for sum and counts, and null for other aggregations.
"""

from __future__ import annotations

from time import perf_counter
from typing import Any

import pandas as pd
from pydantic import Field

from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult, ToolWarning, param_warnings
from app.analytics.params import (
    DateRange,
    Filters,
    Metric,
    ResolvedDateRange,
    StrictParams,
    apply_filters,
    date_mask,
    validate_filters,
)
from app.analytics.tools._common import (
    Outcome,
    aggregate,
    build_result,
    dimension_column,
    grouped,
    metric_column,
    records,
    resolve_range,
    sort_groups,
    unit_of,
    values_of,
)

NAME = "compare_periods"
DESCRIPTION = (
    "Compare a metric between period_a (the period of interest) and period_b (the base): both "
    "values, the absolute change (a - b) and the percentage change relative to b (null when b "
    "is 0). Optionally per value of a category column (dimension)."
)
_ZERO_WHEN_EMPTY = frozenset({"sum", "count", "count_distinct"})


class ComparePeriodsParams(StrictParams):
    metric: Metric
    period_a: DateRange
    period_b: DateRange
    filters: Filters = []
    dimension: str | None = Field(default=None, min_length=1, max_length=200)


def change(a: Any, b: Any) -> tuple[Any, Any]:
    """(a - b, percentage change relative to b); None where it is undefined."""
    if a is None or b is None:
        return None, None
    difference = a - b
    return difference, (None if b == 0 else difference * 100 / abs(b))


def _period(resolved: ResolvedDateRange, value: Any, rows: int) -> dict[str, Any]:
    return {"start": resolved.start, "end": resolved.end, "value": value, "rows": rows}


def _by_dimension(
    a: pd.DataFrame, b: pd.DataFrame, column: Any, dimension: str, agg: str
) -> pd.DataFrame:
    side_a = grouped(a, values_of(a, column), a[dimension], agg)
    side_b = grouped(b, values_of(b, column), b[dimension], agg)
    merged = side_a[["key", "value"]].merge(
        side_b[["key", "value"]], on="key", how="outer", suffixes=("_a", "_b")
    )
    if agg in _ZERO_WHEN_EMPTY:
        merged[["value_a", "value_b"]] = merged[["value_a", "value_b"]].fillna(0)
    pairs = [
        change(None if pd.isna(x) else x, None if pd.isna(y) else y)
        for x, y in zip(merged["value_a"], merged["value_b"], strict=True)
    ]
    merged["value"] = [p[0] for p in pairs]  # the change, so rows sort by it
    merged["pct_change"] = [p[1] for p in pairs]
    ordered = sort_groups(merged, descending=True)
    return ordered.rename(columns={"value": "change"})


def run(params: ComparePeriodsParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    dimension = dimension_column(ctx, params.dimension) if params.dimension else None
    base = apply_filters(
        ctx.frame, validate_filters(params.filters, ctx.data, time_zone=ctx.time_zone)
    )
    range_a = resolve_range(ctx, params.period_a, required=True)
    range_b = resolve_range(ctx, params.period_b, required=True)
    assert range_a is not None and range_b is not None  # noqa: S101 - required=True
    rows_a, rows_b = base[date_mask(base, range_a)], base[date_mask(base, range_b)]
    agg = params.metric.agg
    value_a, value_b = (
        aggregate(values_of(rows_a, column), agg),
        aggregate(values_of(rows_b, column), agg),
    )
    difference, pct = change(value_a, value_b)
    warnings = param_warnings(range_a.warnings) + param_warnings(range_b.warnings)
    data: dict[str, Any] = {
        "period_a": _period(range_a, value_a, len(rows_a)),
        "period_b": _period(range_b, value_b, len(rows_b)),
        "change": difference,
        "pct_change": pct,
    }
    zero_bases = int(value_b == 0)
    chart = choose_chart("comparison")
    if dimension is not None:
        table = _by_dimension(rows_a, rows_b, column, dimension.column_name, agg)
        data["rows"] = records(table)
        zero_bases += int((table["value_b"] == 0).sum())
        chart = choose_chart("categories", categories=len(table), x="key", y="change")
    if zero_bases:
        warnings.append(ToolWarning(code="zero_base", column=column.column_name, count=zero_bases))
    out = Outcome(
        data=data,
        rows_used=len(rows_a) + len(rows_b),
        chart=chart,
        metric=params.metric,
        filters=params.filters,
        grouping={
            "dimension": params.dimension,
            "period_b": {"start": range_b.start, "end": range_b.end},
        },
        date_range=range_a,
        unit=unit_of(column, agg),
        warnings=warnings,
    )
    return build_result(NAME, ctx, started, out)
