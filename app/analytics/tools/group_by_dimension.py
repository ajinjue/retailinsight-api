"""group_by_dimension: a metric per category, ranked.

Rows with a missing category form their own group (key null), so additive group values always
add up to the overall total. normalise = per_day divides each group's value by the number of
distinct calendar days that group has rows on (for sum and count only).

A column derived from the date by Enrich (app/analytics/calendar_groups.py) leaves rows without
a date out, switches a sum or count to per day when its groups pool years or cover unequal
days (grouping.normalise_reason), and lists day_of_week, month, quarter and season in calendar
order with a rank.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Literal

import pandas as pd
from pydantic import Field

from app.analytics.calendar_groups import (
    CalendarDimension,
    calendar_dimension,
    calendar_order,
    day_counts,
    grouping_fields,
    normalise_reason,
    pooled,
)
from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult, ToolWarning
from app.analytics.params import (
    DateRange,
    Filters,
    Metric,
    ParameterError,
    StrictParams,
    calendar_dates,
    date_column,
    quoted,
)
from app.analytics.tools._common import (
    Outcome,
    Scope,
    blank_mask,
    build_result,
    capped,
    dimension_column,
    grouped,
    metric_column,
    metric_fields,
    metric_values,
    records,
    scope,
    sort_groups,
    used_rows,
)
from app.analytics.value_bands import band_fields, band_order

NAME = "group_by_dimension"
DESCRIPTION = (
    "Compute a metric for each value of a category column (dimension), ranked. normalise "
    "per_day divides each group's total by its number of distinct days (for comparing groups "
    "that occur on different numbers of days, such as holidays). share adds each group's share "
    "of the total; set it only when the user asks for a share or mix. agg ratio: no per_day "
    "or share."
)
ADDITIVE = frozenset({"sum", "count"})


class GroupByDimensionParams(StrictParams):
    metric: Metric
    dimension: str = Field(min_length=1, max_length=200)
    filters: Filters = []
    date_range: DateRange | None = None
    sort: Literal["desc", "asc"] = "desc"
    normalise: Literal["none", "per_day"] = "none"
    share: bool = False


@dataclass(frozen=True)
class Grouping:
    """How the groups were computed: per day or not, and why per day was chosen."""

    per_day: bool
    reason: str | None = None
    calendar: CalendarDimension | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def group_table(params: GroupByDimensionParams, ctx: ToolContext) -> tuple[pd.DataFrame, Scope]:
    """The unsorted group table and the scoped rows it was computed from."""
    table, rows, _ = grouped_by(params, ctx)
    return table, rows


def grouped_by(
    params: GroupByDimensionParams, ctx: ToolContext
) -> tuple[pd.DataFrame, Scope, Grouping]:
    column = metric_column(ctx, params.metric)
    dimension = dimension_column(ctx, params.dimension)
    if params.normalise == "per_day" and params.metric.agg not in ADDITIVE:
        raise ParameterError(
            f"Invalid parameters: per_day needs sum or count, not {params.metric.agg} "
            f"(column {quoted(column.column_name)})."
        )
    if params.metric.agg == "ratio" and params.share:
        raise ParameterError(
            "Invalid parameters: share does not apply to agg ratio (a percentage or a price "
            f"per group has no share of a total; column {quoted(column.column_name)})."
        )
    calendar = calendar_dimension(dimension)
    # Per day divides by the days with rows: rows without a date have no day, so they stay out;
    # so do they for a column derived from the date (they have no weekday or holiday flag).
    need_dates = params.normalise == "per_day" or calendar is not None
    rows = scope(ctx, params.filters, params.date_range, need_dates=need_dates)
    frame = rows.frame
    keys = frame[dimension.column_name]
    grouping = Grouping(per_day=params.normalise == "per_day", calendar=calendar)
    # A share question keeps totals: a share of per-day averages means nothing.
    if (
        calendar is not None
        and not grouping.per_day
        and not params.share
        and params.metric.agg in ADDITIVE
    ):
        reason = normalise_reason(calendar, frame, keys)
        if reason is not None:
            extra = pooled(calendar, frame, keys) if reason == "pooled_years" else {}
            grouping = Grouping(True, reason, calendar, extra)
    if calendar is not None:
        fields = grouping_fields(calendar, frame)
        grouping = Grouping(grouping.per_day, grouping.reason, calendar, grouping.extra | fields)
    agg = params.metric.agg
    used = ~blank_mask(frame, column, agg)
    table = grouped(frame, metric_values(frame, column, agg), keys, agg, used=used)
    if grouping.per_day and not table.empty:
        days_column = date_column(ctx.data).column_name
        days = calendar_dates(frame[days_column]).groupby(keys, dropna=False, sort=False).nunique()
        table["days"] = days.to_numpy()
        table["value"] = table["value"].astype(float) / table["days"].where(table["days"] > 0)
    return table, rows, grouping


def run(params: GroupByDimensionParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    table, rows, how = grouped_by(params, ctx)
    used = used_rows(rows.frame, column, params.metric.agg, rows.warnings)
    # A share of a sum of per-day averages means nothing: per day has no share column.
    if params.metric.agg in ADDITIVE and not how.per_day and not table.empty:
        total = table["value"].astype(float).sum()
        table["share_pct"] = table["value"].astype(float) * 100 / total if total else None
    bands = band_fields(dimension_column(ctx, params.dimension))
    if how.calendar is not None and how.calendar.ordered and not table.empty:
        table = calendar_order(table, how.calendar, descending=params.sort == "desc")
    elif bands is not None and not table.empty:
        table = band_order(table, descending=params.sort == "desc")
    else:
        table = sort_groups(table, descending=params.sort == "desc")
    warnings = list(used.warnings)
    if table["key"].isna().any():
        # Every row without a category, derived_blank ones too (the group's rows leave them out).
        missing = int(rows.frame[params.dimension].isna().sum())
        warnings.append(ToolWarning(code="missing_values", column=params.dimension, count=missing))
    groups = len(table)
    table = capped(table, warnings)
    chart = choose_chart(
        "categories",
        categories=groups,
        share_requested=params.share and not how.per_day,
        x="key",
        y="value",
    )
    out = Outcome(
        data={"rows": records(table), "groups": groups, **_days(params, rows, how)},
        rows_used=used.count,
        scope_rows=len(rows.frame),
        chart=chart,
        grouping=_grouping(params, how) | (bands or {}),
        date_range=rows.date_range,
        **metric_fields(params, column),
        warnings=warnings,
    )
    return build_result(NAME, ctx, started, out)


def _days(params: GroupByDimensionParams, rows: Scope, how: Grouping) -> dict[str, Any]:
    """Per day by a calendar column: the days behind the averages (calendar_groups)."""
    if how.calendar is None or not how.per_day:
        return {}
    counts = day_counts(how.calendar, rows.frame, rows.frame[params.dimension])
    return {"calendar_days": counts} if counts else {}


def _grouping(params: GroupByDimensionParams, how: Grouping) -> dict[str, Any]:
    grouping: dict[str, Any] = {
        "dimension": params.dimension,
        "normalise": "per_day" if how.per_day else params.normalise,
    }
    if how.reason is not None:
        grouping["normalise_reason"] = how.reason
    return grouping | how.extra
