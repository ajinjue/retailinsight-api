"""missingness_report: missing values per column, most missing first.

Columns added by Enrich are left out unless listed: they are empty by design (holiday_name on
ordinary days, every derived value on rows without a date); data.derived_left_out counts them.
"""

from __future__ import annotations

from time import perf_counter
from typing import Annotated

from pydantic import Field

from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import StrictParams
from app.analytics.tools._common import Outcome, build_result

NAME = "missingness_report"
DESCRIPTION = (
    "Count missing values per column (all columns, or the listed ones), with the percentage of "
    "rows missing, most missing first."
)

ColumnName = Annotated[str, Field(min_length=1, max_length=200)]


class MissingnessReportParams(StrictParams):
    columns: Annotated[list[ColumnName], Field(max_length=100)] | None = None


def run(params: MissingnessReportParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    frame = ctx.frame
    rows = len(frame)
    derived = [c.column_name for c in ctx.data.columns if c.is_derived]
    names = params.columns or [c.column_name for c in ctx.data.columns if not c.is_derived]
    left_out = 0 if params.columns else len(derived)
    positions = {name: i for i, name in enumerate(dict.fromkeys(names))}
    counts: list[tuple[str, int]] = []
    for name in dict.fromkeys(names):  # each column once, in the given order
        column = ctx.data.column(name)
        counts.append((column.column_name, int(frame[column.column_name].isna().sum())))
    counts.sort(key=lambda item: (-item[1], positions.get(item[0], 0)))
    report = [
        {"column": name, "missing": missing, "missing_pct": 100 * missing / rows if rows else 0.0}
        for name, missing in counts
    ]
    with_missing = sum(1 for _, missing in counts if missing)
    chart = choose_chart("categories", categories=with_missing, x="column", y="missing")
    out = Outcome(
        data={
            "columns": report,
            "rows": rows,
            "columns_with_missing": with_missing,
            **({"derived_left_out": left_out} if left_out else {}),
        },
        rows_used=rows,
        chart=chart,
        unit="count",
        grouping={"columns": list(dict.fromkeys(names))},
    )
    return build_result(NAME, ctx, started, out)
