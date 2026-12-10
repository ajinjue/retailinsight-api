"""correlation_check: Pearson or Spearman correlation between two numeric columns.

Spearman is the Pearson coefficient of the average ranks. Only rows where both values are
present and finite count (n). Fewer than MIN_PAIRS rows are refused. Every result carries a
not_causation warning; a constant column gives a null coefficient with a constant_values
warning.
"""

from __future__ import annotations

from time import perf_counter
from typing import Literal

import numpy as np
from pydantic import Field

from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult, ToolWarning
from app.analytics.params import DateRange, Filters, ParameterError, StrictParams, quoted
from app.analytics.tools._common import NUMERIC, Outcome, build_result, scope, values_of

NAME = "correlation_check"
DESCRIPTION = (
    "Measure how two numeric columns move together (Pearson or Spearman coefficient, -1 to 1) "
    "over rows where both are present, with the number of rows n. Correlation is not "
    "causation. Needs at least 10 rows."
)
MIN_PAIRS = 10
MAX_POINTS = 1_000


class CorrelationCheckParams(StrictParams):
    x: str = Field(min_length=1, max_length=200)
    y: str = Field(min_length=1, max_length=200)
    method: Literal["pearson", "spearman"] = "pearson"
    filters: Filters = []
    date_range: DateRange | None = None


def run(params: CorrelationCheckParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    x, y = ctx.data.column(params.x), ctx.data.column(params.y)
    for column in (x, y):
        if column.inferred_type not in NUMERIC:
            raise ParameterError(
                f"Invalid parameters: column {quoted(column.column_name)} is "
                f"{column.inferred_type}; correlation needs numeric columns."
            )
    rows = scope(ctx, params.filters, params.date_range)
    xs = values_of(rows.frame, x).astype(float)
    ys = values_of(rows.frame, y).astype(float)
    both = xs.notna() & ys.notna()
    xs, ys = xs[both], ys[both]
    n = len(xs)
    if n < MIN_PAIRS:
        raise ParameterError(
            f"Invalid parameters: columns {quoted(x.column_name)} and {quoted(y.column_name)} "
            f"have {n} rows with both values; a correlation needs at least {MIN_PAIRS}."
        )
    warnings = [*rows.warnings, ToolWarning(code="not_causation")]
    constant = [c.column_name for c, s in ((x, xs), (y, ys)) if s.nunique() < 2]
    if params.method == "spearman":  # Pearson on average ranks (ties share their mean rank)
        coefficient = None if constant else float(xs.rank().corr(ys.rank()))
    else:
        coefficient = None if constant else float(xs.corr(ys))
    warnings.extend(ToolWarning(code="constant_values", column=name) for name in constant)
    picks = np.unique(np.linspace(0, n - 1, num=min(n, MAX_POINTS)).astype(int))
    points = [[float(a), float(b)] for a, b in zip(xs.iloc[picks], ys.iloc[picks], strict=True)]
    out = Outcome(
        data={"coefficient": coefficient, "n": n, "method": params.method, "points": points},
        rows_used=n,
        chart=choose_chart("two_numeric", x=x.column_name, y=y.column_name),
        filters=params.filters,
        grouping={"x": x.column_name, "y": y.column_name},
        date_range=rows.date_range,
        unit="ratio",
        warnings=warnings,
    )
    return build_result(NAME, ctx, started, out)
