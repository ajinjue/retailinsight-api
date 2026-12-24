"""top_bottom_n: the best or worst N categories by a metric (missing categories excluded).

Ranking by a column derived from the date by Enrich (app/analytics/calendar_groups.py) leaves
rows without a date out and ranks a sum or count per day when the groups pool years or cover
unequal days (grouping.normalise and normalise_reason), as group_by_dimension does.
"""

from __future__ import annotations

from time import perf_counter
from typing import Any, Literal

from pydantic import Field

from app.analytics.calendar_groups import (
    calendar_dimension,
    day_counts,
    grouping_fields,
    normalise_reason,
    pooled,
)
from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import (
    DateRange,
    Filters,
    Metric,
    StrictParams,
    calendar_dates,
    date_column,
)
from app.analytics.tools._common import (
    Outcome,
    build_result,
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
from app.analytics.value_bands import band_fields

NAME = "top_bottom_n"
ADDITIVE = frozenset({"sum", "count"})
DESCRIPTION = (
    "Rank the values of a category column (dimension) by a metric and return the top or bottom "
    "n (1 to 50). Ties are ordered by the category name."
)


class TopBottomNParams(StrictParams):
    metric: Metric
    dimension: str = Field(min_length=1, max_length=200)
    n: int = Field(default=10, ge=1, le=50)
    direction: Literal["top", "bottom"] = "top"
    filters: Filters = []
    date_range: DateRange | None = None


def run(params: TopBottomNParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    dimension = dimension_column(ctx, params.dimension)
    calendar = calendar_dimension(dimension)
    rows = scope(ctx, params.filters, params.date_range, need_dates=calendar is not None)
    frame = rows.frame
    keys = frame[dimension.column_name]
    used = used_rows(frame, column, params.metric.agg, rows.warnings)
    values = metric_values(frame, column, params.metric.agg)
    table = grouped(frame, values, keys, params.metric.agg, used=used.mask)
    grouping: dict[str, Any] = {
        "dimension": params.dimension,
        "n": params.n,
        "direction": params.direction,
    }
    reason = None
    if calendar is not None and params.metric.agg in ADDITIVE:
        reason = normalise_reason(calendar, frame, keys)
    if reason is not None and not table.empty:
        days_column = date_column(ctx.data).column_name
        days = calendar_dates(frame[days_column]).groupby(keys, dropna=False, sort=False).nunique()
        table["days"] = days.to_numpy()
        table["value"] = table["value"].astype(float) / table["days"].where(table["days"] > 0)
        grouping |= {"normalise": "per_day", "normalise_reason": reason}
        if reason == "pooled_years" and calendar is not None:
            grouping |= pooled(calendar, frame, keys)
    if calendar is not None:
        grouping |= grouping_fields(calendar, frame)
    grouping |= band_fields(dimension) or {}
    behind: dict[str, Any] = {}
    if reason is not None and calendar is not None:
        counts = day_counts(calendar, frame, keys)
        behind = {"calendar_days": counts} if counts else {}
    table = table[table["key"].notna() & table["value"].notna()]
    ranked = sort_groups(table, descending=params.direction == "top").head(params.n)
    ranked.insert(0, "rank", range(1, len(ranked) + 1))
    out = Outcome(
        data={"rows": records(ranked), "groups": len(table), **behind},
        rows_used=used.count,
        scope_rows=len(frame),
        chart=choose_chart("categories", categories=len(ranked), x="key", y="value"),
        grouping=grouping,
        date_range=rows.date_range,
        **metric_fields(params, column),
        warnings=used.warnings,
    )
    return build_result(NAME, ctx, started, out)
