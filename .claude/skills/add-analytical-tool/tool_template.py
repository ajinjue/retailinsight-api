# Template for a new analytical tool (copied from app/analytics/tools/aggregate_metric.py).
# Copy to app/analytics/tools/<tool_name>.py, then rename NAME, DESCRIPTION, the params model
# and the computation; register it in app/analytics/registry.py.
"""aggregate_metric: one number (sum, mean, median, count, count_distinct, min or max)."""

from __future__ import annotations

from time import perf_counter

from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import DateRange, Filters, Metric, StrictParams
from app.analytics.tools._common import (
    Outcome,
    aggregate,
    build_result,
    metric_column,
    scope,
    unit_of,
    values_of,
)

NAME = "aggregate_metric"
DESCRIPTION = (
    "Compute one number: a metric (column and aggregation) over the rows that match the filters "
    "and the date range. Returns the value and the number of rows used."
)


class AggregateMetricParams(StrictParams):
    metric: Metric
    filters: Filters = []
    date_range: DateRange | None = None


def run(params: AggregateMetricParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    rows = scope(ctx, params.filters, params.date_range)
    value = aggregate(values_of(rows.frame, column), params.metric.agg)
    out = Outcome(
        data={"value": value},
        rows_used=len(rows.frame),
        chart=choose_chart("value"),
        metric=params.metric,
        filters=params.filters,
        date_range=rows.date_range,
        unit=unit_of(column, params.metric.agg),
        warnings=rows.warnings,
    )
    return build_result(NAME, ctx, started, out)
