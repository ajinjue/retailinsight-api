"""aggregate_metric: one number (sum, mean, median, count, count_distinct, min, max or ratio)."""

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
    metric_fields,
    metric_values,
    scope,
    used_rows,
)

NAME = "aggregate_metric"
DESCRIPTION = (
    "Compute one number: a metric (column and aggregation) over the rows that match the filters "
    "and the date range. Returns the value and the number of rows used. agg ratio (only "
    "gross_margin_pct, unit_price_calc) divides the totals."
)


class AggregateMetricParams(StrictParams):
    metric: Metric
    filters: Filters = []
    date_range: DateRange | None = None


def run(params: AggregateMetricParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    rows = scope(ctx, params.filters, params.date_range)
    agg = params.metric.agg
    value = aggregate(metric_values(rows.frame, column, agg), agg)
    used = used_rows(rows.frame, column, agg, rows.warnings)
    out = Outcome(
        data={"value": value},
        rows_used=used.count,
        scope_rows=len(rows.frame),
        chart=choose_chart("value"),
        date_range=rows.date_range,
        **metric_fields(params, column),
        warnings=used.warnings,
    )
    return build_result(NAME, ctx, started, out)
