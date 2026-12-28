"""time_series_summary: a metric per day, week (from Monday), month or quarter.

Every period between the range's start and end is listed, including periods without rows
(sum and counts 0, other aggregations null). A period with rows of which none has a value
has an empty value, also for sum. A first or last period that the range only
partly covers is flagged with a partial_period warning. The summary gives the mean, minimum and
maximum of the period values (dates, for min or max of a date column; their mean is a
timestamp).
"""

from __future__ import annotations

from datetime import date, timedelta
from time import perf_counter
from typing import Any, Literal

import pandas as pd

from app.analytics.charts import choose_chart
from app.analytics.contract import MAX_RESULT_ROWS, ToolContext, ToolResult, ToolWarning
from app.analytics.params import (
    DateRange,
    Filters,
    Metric,
    ParameterError,
    StrictParams,
    calendar_dates,
)
from app.analytics.tools._common import (
    ZERO_WHEN_EMPTY,
    Outcome,
    build_result,
    grouped,
    metric_column,
    metric_fields,
    metric_values,
    records,
    scope,
    used_rows,
)

NAME = "time_series_summary"
DESCRIPTION = (
    "Compute a metric for each day, week (starting Monday), month or quarter in the date range, "
    "with the mean, minimum and maximum across periods. Partly covered first or last periods "
    "are flagged. agg ratio has no mean."
)
Grain = Literal["day", "week", "month", "quarter"]
_FREQ = {"day": "D", "week": "W-MON", "month": "MS", "quarter": "QS"}


class TimeSeriesSummaryParams(StrictParams):
    metric: Metric
    grain: Grain = "month"
    filters: Filters = []
    date_range: DateRange | None = None


def period_starts(days: pd.Series, grain: Grain) -> pd.Series:
    """The first day of each value's period (weeks start on Monday)."""
    if grain == "day":
        return days
    if grain == "week":
        return days - pd.to_timedelta(days.dt.day_of_week, unit="D")
    return days.dt.to_period("M" if grain == "month" else "Q").dt.start_time


def _floor(day: date, grain: Grain) -> pd.Timestamp:
    result: pd.Timestamp = period_starts(pd.Series([pd.Timestamp(day)]), grain).iloc[0]
    return result


def _period_end(start: pd.Timestamp, grain: Grain) -> date:
    following: pd.Timestamp = pd.date_range(start, periods=2, freq=_FREQ[grain])[1]
    end: date = (following - timedelta(days=1)).date()
    return end


def _partial_periods(
    start: date, end: date, first: pd.Timestamp, last: pd.Timestamp, grain: Grain
) -> list[ToolWarning]:
    """Warnings for a first or last period that the range covers only in part."""
    head = start > first.date()
    tail = end < _period_end(last, grain)
    if first == last:
        return [ToolWarning(code="partial_period", start=start, end=end)] if head or tail else []
    found = []
    if head:
        found.append(ToolWarning(code="partial_period", start=start, end=_period_end(first, grain)))
    if tail:
        found.append(ToolWarning(code="partial_period", start=last.date(), end=end))
    return found


def _summary(table: pd.DataFrame, agg: str = "sum") -> dict[str, Any]:
    """The mean, lowest and highest periods; a ratio has no mean (it would average
    percentages or prices of periods of different sizes)."""
    found = _extremes(table)
    if agg == "ratio":
        found["mean"] = None
    return found


def _extremes(table: pd.DataFrame) -> dict[str, Any]:
    present = table[table["value"].notna()]
    if present.empty:
        return {"mean": None, "min": None, "max": None, "min_period": None, "max_period": None}
    values = present["value"]
    if not pd.api.types.is_datetime64_any_dtype(values):
        values = values.astype(float)
    return {
        "mean": values.mean(),
        "min": present["value"].min(),
        "max": present["value"].max(),
        "min_period": present.loc[values.idxmin(), "period_start"],
        "max_period": present.loc[values.idxmax(), "period_start"],
    }


def run(params: TimeSeriesSummaryParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    rows = scope(ctx, params.filters, params.date_range, need_dates=True)
    resolved = rows.date_range
    assert resolved is not None  # noqa: S101 - need_dates resolves a range or raises
    grain = params.grain
    first, last = _floor(resolved.start, grain), _floor(resolved.end, grain)
    periods = pd.date_range(first, last, freq=_FREQ[grain])
    if len(periods) > MAX_RESULT_ROWS:
        raise ParameterError(
            f"Invalid parameters: {len(periods)} periods are too many for grain {grain}; "
            "use a coarser grain or a shorter date range."
        )
    frame = rows.frame
    keys = period_starts(calendar_dates(frame[resolved.column]), grain)
    used = used_rows(frame, column, params.metric.agg, rows.warnings)
    values = metric_values(frame, column, params.metric.agg)
    table = grouped(frame, values, keys, params.metric.agg, used=used.mask)
    table = table.set_index("key")
    absent = ~periods.isin(table.index)  # periods without any row
    table = table.reindex(periods)
    table["rows"] = table["rows"].fillna(0).astype(int)
    if params.metric.agg in ZERO_WHEN_EMPTY:
        table["value"] = table["value"].mask(absent, 0)
    table = table.rename_axis("period_start").reset_index()
    warnings = list(used.warnings)
    warnings.extend(_partial_periods(resolved.start, resolved.end, first, last, grain))
    out = Outcome(
        data={"rows": records(table), "summary": _summary(table, params.metric.agg)},
        rows_used=used.count,
        scope_rows=len(frame),
        chart=choose_chart("time_series", categories=len(table), x="period_start", y="value"),
        grouping={"grain": grain, "date_column": resolved.column},
        date_range=resolved,
        **metric_fields(params, column),
        warnings=warnings,
    )
    return build_result(NAME, ctx, started, out)
