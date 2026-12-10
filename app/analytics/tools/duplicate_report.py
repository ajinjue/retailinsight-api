"""duplicate_report: rows that repeat an earlier row (all columns or a subset), with examples."""

from __future__ import annotations

from time import perf_counter
from typing import Annotated

from pydantic import Field

from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import StrictParams
from app.analytics.tools._common import Outcome, build_result

NAME = "duplicate_report"
DESCRIPTION = (
    "Count duplicate rows: rows equal to an earlier row on all columns, or on the listed "
    "columns only. Returns the count, the percentage of rows and up to 5 examples."
)
MAX_EXAMPLES = 5

ColumnName = Annotated[str, Field(min_length=1, max_length=200)]


class DuplicateReportParams(StrictParams):
    subset: Annotated[list[ColumnName], Field(min_length=1, max_length=100)] | None = None


def run(params: DuplicateReportParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    frame = ctx.frame
    names = (
        [ctx.data.column(n).column_name for n in dict.fromkeys(params.subset)]
        if params.subset
        else [c.column_name for c in ctx.data.columns if c.column_name in frame.columns]
    )
    rows = len(frame)
    repeated = frame.duplicated(subset=names, keep="first") if rows else frame.index == -1
    count = int(repeated.sum())
    examples = []
    if count:
        sizes = frame.groupby(names, dropna=False, sort=False)[names[0]].transform("size")
        first = frame[repeated].drop_duplicates(subset=names).head(MAX_EXAMPLES)
        for index, row in first[names].iterrows():
            examples.append({"values": list(row), "occurrences": int(sizes.loc[index])})
    data = {
        "duplicate_rows": count,
        "duplicate_pct": 100 * count / rows if rows else 0.0,
        "rows": rows,
        "columns": names,
        "examples": examples,
    }
    out = Outcome(
        data=data,
        rows_used=rows,
        chart=choose_chart("value"),
        unit="count",
        grouping={"subset": params.subset},
    )
    return build_result(NAME, ctx, started, out)
