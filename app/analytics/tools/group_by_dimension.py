"""group_by_dimension: a metric per category, ranked.

Rows with a missing category form their own group (key null), so additive group values always
add up to the overall total. normalise = per_day divides each group's value by the number of
distinct calendar days that group has rows on (for sum and count only).
"""

from __future__ import annotations

from time import perf_counter
from typing import Literal

import pandas as pd
from pydantic import Field

from app.analytics.charts import choose_chart
from app.analytics.contract import MAX_RESULT_ROWS, ToolContext, ToolResult, ToolWarning
from app.analytics.params import (
    DateRange,
    Filters,
    Metric,
    ParameterError,
    StrictParams,
    calendar_dates,
    date_column,
)
from app.analytics.tools._common import (
    Outcome,
    Scope,
    build_result,
    dimension_column,
    grouped,
    metric_column,
    quoted,
    records,
    scope,
    sort_groups,
    unit_of,
    values_of,
)

NAME = "group_by_dimension"
DESCRIPTION = (
    "Compute a metric for each value of a category column (dimension), ranked. normalise "
    "per_day divides each group's total by its number of distinct days (for comparing groups "
    "that occur on different numbers of days, such as holidays). share adds each group's share "
    "of the total; set it only when the user asks for a share or mix."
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


def group_table(params: GroupByDimensionParams, ctx: ToolContext) -> tuple[pd.DataFrame, Scope]:
    """The unsorted group table and the scoped rows it was computed from."""
    column = metric_column(ctx, params.metric)
    dimension = dimension_column(ctx, params.dimension)
    if params.normalise == "per_day" and params.metric.agg not in ADDITIVE:
        raise ParameterError(
            f"Invalid parameters: per_day needs sum or count, not {params.metric.agg} "
            f"(column {quoted(column.column_name)})."
        )
    rows = scope(ctx, params.filters, params.date_range)
    frame = rows.frame
    keys = frame[dimension.column_name]
    table = grouped(frame, values_of(frame, column), keys, params.metric.agg)
    if params.normalise == "per_day" and not table.empty:
        days_column = date_column(ctx.data).column_name
        days = calendar_dates(frame[days_column]).groupby(keys, dropna=False, sort=False).nunique()
        table["days"] = days.to_numpy()
        table["value"] = table["value"].astype(float) / table["days"].where(table["days"] > 0)
    return table, rows


def run(params: GroupByDimensionParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    table, rows = group_table(params, ctx)
    used = len(rows.frame)
    if params.metric.agg in ADDITIVE and not table.empty:
        total = table["value"].astype(float).sum()
        table["share_pct"] = table["value"].astype(float) * 100 / total if total else None
    table = sort_groups(table, descending=params.sort == "desc")
    warnings = list(rows.warnings)
    if table["key"].isna().any():
        missing = int(table.loc[table["key"].isna(), "rows"].sum())
        warnings.append(ToolWarning(code="missing_values", column=params.dimension, count=missing))
    groups = len(table)
    if groups > MAX_RESULT_ROWS:
        table = table.head(MAX_RESULT_ROWS)
        warnings.append(ToolWarning(code="truncated", count=groups))
    chart = choose_chart(
        "categories", categories=groups, share_requested=params.share, x="key", y="value"
    )
    out = Outcome(
        data={"rows": records(table), "groups": groups},
        rows_used=used,
        chart=chart,
        metric=params.metric,
        filters=params.filters,
        grouping={"dimension": params.dimension, "normalise": params.normalise},
        date_range=rows.date_range,
        unit=unit_of(column, params.metric.agg),
        warnings=warnings,
    )
    return build_result(NAME, ctx, started, out)
