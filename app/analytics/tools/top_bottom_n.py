"""top_bottom_n: the best or worst N categories by a metric (missing categories excluded)."""

from __future__ import annotations

from time import perf_counter
from typing import Literal

from pydantic import Field

from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import DateRange, Filters, Metric, StrictParams
from app.analytics.tools._common import (
    Outcome,
    build_result,
    dimension_column,
    grouped,
    metric_column,
    records,
    scope,
    sort_groups,
    unit_of,
    values_of,
)

NAME = "top_bottom_n"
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
    rows = scope(ctx, params.filters, params.date_range)
    frame = rows.frame
    table = grouped(
        frame, values_of(frame, column), frame[dimension.column_name], params.metric.agg
    )
    table = table[table["key"].notna() & table["value"].notna()]
    ranked = sort_groups(table, descending=params.direction == "top").head(params.n)
    ranked.insert(0, "rank", range(1, len(ranked) + 1))
    out = Outcome(
        data={"rows": records(ranked), "groups": len(table)},
        rows_used=len(frame),
        chart=choose_chart("categories", categories=len(ranked), x="key", y="value"),
        metric=params.metric,
        filters=params.filters,
        grouping={"dimension": params.dimension, "n": params.n, "direction": params.direction},
        date_range=rows.date_range,
        unit=unit_of(column, params.metric.agg),
        warnings=rows.warnings,
    )
    return build_result(NAME, ctx, started, out)
