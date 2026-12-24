"""compare_periods: a metric in period A against period B (the base).

change = value_a - value_b and pct_change = change / |value_b| * 100, so swapping the periods
negates the change. The same calendar periods (SAME_PERIODS), or two that the data clips to
the same days (SAME_DATA), are refused.
A zero base gives pct_change null with a zero_base warning. With a dimension, the same
comparison is made per category; a category without rows in one period counts 0 for sum
and counts, and null for other aggregations. A period or category whose rows all lack a value
has an empty value (also for sum), so its change is null. Categories are sorted by change
(largest first) and capped at MAX_RESULT_ROWS with a truncated warning. row_count_used counts
each row once, also when the periods overlap.

For min or max of a date column the values are dates: change is the difference in days
(data.change_unit = "days") and pct_change is null, since a percentage of a date means nothing.
"""

from __future__ import annotations

from time import perf_counter
from typing import Any

import pandas as pd
from pydantic import Field

from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult, ToolWarning
from app.analytics.params import (
    DateRange,
    Filters,
    Metric,
    ParameterError,
    ResolvedDateRange,
    StrictParams,
)
from app.analytics.tools._common import (
    DATE_TYPES,
    ZERO_WHEN_EMPTY,
    Outcome,
    aggregate,
    blank_mask,
    build_result,
    capped,
    dimension_column,
    filtered,
    grouped,
    in_range,
    metric_column,
    metric_fields,
    metric_values,
    records,
    refuse_outside,
    resolve_range,
    sort_groups,
    undated_rows,
    unit_of,
    used_rows,
)
from app.analytics.value_bands import band_fields

NAME = "compare_periods"
DESCRIPTION = (
    "Compare a metric between period_a (the period of interest) and period_b (the base): both "
    "values, the absolute change (a - b) and the percentage change relative to b (null when b "
    "is 0). Optionally per value of a category column (dimension). With agg ratio a gross margin "
    "changes in percentage points."
)


# A period compared with itself is never what was asked: refused, so the routing retry can
# correct it (paths only, no values; the message goes back to the model).
SAME_PERIODS = (
    "Invalid parameters: period_a and period_b resolve to the same dates; compare two "
    "different periods. Give period_b different dates, for example the month or quarter "
    "before."
)
# Two different periods that the data clips to the same days would show the same rows on
# both sides; refused too, with a message that says why (code review, 2026-12-16).
SAME_DATA = (
    "Invalid parameters: period_a and period_b are different periods, but the data covers "
    "the same days in both, so they would compare the same rows; choose periods with "
    "different data, or ask which periods to compare."
)


class ComparePeriodsParams(StrictParams):
    metric: Metric
    period_a: DateRange
    period_b: DateRange
    filters: Filters = []
    dimension: str | None = Field(default=None, min_length=1, max_length=200)


def change(a: Any, b: Any, *, dates: bool = False) -> tuple[Any, Any]:
    """(a - b, percentage change relative to b); None where it is undefined.

    For dates (ISO text or timestamps) the change is in days and there is no percentage.
    """
    if a is None or b is None:
        return None, None
    if dates:
        days = float((pd.Timestamp(a) - pd.Timestamp(b)) / pd.Timedelta(days=1))
        return (int(days) if days.is_integer() else days), None
    difference = a - b
    return difference, (None if b == 0 else difference * 100 / abs(b))


def _period(resolved: ResolvedDateRange, value: Any, rows: int) -> dict[str, Any]:
    return {"start": resolved.start, "end": resolved.end, "value": value, "rows": rows}


def _used(rows: pd.DataFrame, column: Any, agg: str) -> int:
    """A period's rows that the metric uses (derived_blank rows left out)."""
    return int((~blank_mask(rows, column, agg)).sum())


def _by_dimension(
    a: pd.DataFrame, b: pd.DataFrame, column: Any, dimension: str, agg: str, *, unit: str
) -> pd.DataFrame:
    """unit: "days" (min or max of dates), "points" (a gross margin: no percentage change) or
    "value"."""
    dates, points = unit == "days", unit == "points"
    side_a = grouped(a, metric_values(a, column, agg), a[dimension], agg)
    side_b = grouped(b, metric_values(b, column, agg), b[dimension], agg)
    merged = side_a[["key", "value"]].merge(
        side_b[["key", "value"]], on="key", how="outer", suffixes=("_a", "_b")
    )
    if agg in ZERO_WHEN_EMPTY:  # 0 only where the category has no rows in that period
        for side, name in ((side_a, "value_a"), (side_b, "value_b")):
            absent = ~merged["key"].isin(side["key"])
            merged[name] = merged[name].mask(absent, 0)
    pairs = [
        change(None if pd.isna(x) else x, None if pd.isna(y) else y, dates=dates)
        for x, y in zip(merged["value_a"], merged["value_b"], strict=True)
    ]
    merged["value"] = [p[0] for p in pairs]  # the change, so rows sort by it
    merged["pct_change"] = [None if points else p[1] for p in pairs]
    ordered = sort_groups(merged, descending=True)
    return ordered.rename(columns={"value": "change"})


def run(params: ComparePeriodsParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    dimension = dimension_column(ctx, params.dimension) if params.dimension else None
    base = filtered(ctx, params.filters)
    range_a = resolve_range(ctx, params.period_a, required=True, allow_outside=True)
    range_b = resolve_range(ctx, params.period_b, required=True, allow_outside=True)
    assert range_a is not None and range_b is not None  # noqa: S101 - required=True
    refuse_outside(range_a, range_b)  # names one period, or both when both are outside
    if (range_a.period_start, range_a.period_end) == (range_b.period_start, range_b.period_end):
        raise ParameterError(SAME_PERIODS)
    if (range_a.start, range_a.end) == (range_b.start, range_b.end):
        raise ParameterError(SAME_DATA)  # different periods, but the data covers the same days
    scope_a, scope_b = in_range(base, range_a), in_range(base, range_b)
    rows_a, rows_b = scope_a.frame, scope_b.frame
    agg = params.metric.agg
    dates = agg in ("min", "max") and column.inferred_type in DATE_TYPES
    value_a, value_b = (
        aggregate(metric_values(rows_a, column, agg), agg),
        aggregate(metric_values(rows_b, column, agg), agg),
    )
    difference, pct = change(value_a, value_b, dates=dates)
    # A gross margin (%) changes in percentage points: a percentage of a percentage is not given.
    points = agg == "ratio" and unit_of(column, agg) == "percent"
    if points:
        pct = None
    both = pd.concat([rows_a, rows_b[~rows_b.index.isin(rows_a.index)]])
    used = used_rows(both, column, agg, [*scope_a.warnings, *scope_b.warnings])
    warnings = list(used.warnings)
    warnings.extend(undated_rows(base, range_a, included=False))  # counted once
    data: dict[str, Any] = {
        "period_a": _period(range_a, value_a, _used(rows_a, column, agg)),
        "period_b": _period(range_b, value_b, _used(rows_b, column, agg)),
        "change": difference,
        "pct_change": pct,
    }
    if dates:
        data["change_unit"] = "days"
    if points:
        data["change_unit"] = "points"
    zero_bases = 0 if dates or points else int(value_b == 0)
    chart = choose_chart("comparison")
    if dimension is not None:
        unit = "days" if dates else "points" if points else "value"
        table = _by_dimension(rows_a, rows_b, column, dimension.column_name, agg, unit=unit)
        if not dates and not points:
            zero_bases += int((table["value_b"] == 0).sum())
        chart = choose_chart("categories", categories=len(table), x="key", y="change")
    if zero_bases:
        warnings.append(ToolWarning(code="zero_base", column=column.column_name, count=zero_bases))
    if dimension is not None:
        # Sorted by change (largest first), then capped like the other per-category tools.
        data["rows"] = records(capped(table, warnings))
    out = Outcome(
        data=data,
        rows_used=used.count,  # overlapping periods count once
        scope_rows=len(both),
        chart=chart,
        grouping={
            "dimension": params.dimension,
            "period_b": {"start": range_b.start, "end": range_b.end},
            **((band_fields(dimension) or {}) if dimension is not None else {}),
        },
        date_range=range_a,
        **metric_fields(params, column),
        warnings=warnings,
    )
    return build_result(NAME, ctx, started, out)
