"""dataset_overview: dimensions, columns and roles, date coverage and a quality summary.

Columns added by Enrich are marked derived and counted in derived_column_count; their empty
cells (by design) are not counted in missing_cells.
"""

from __future__ import annotations

from time import perf_counter

from app.analytics.charts import choose_chart
from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import ParameterError, StrictParams, date_column, effective_role
from app.analytics.tools._common import Outcome, build_result, resolve_range

NAME = "dataset_overview"
DESCRIPTION = (
    "Describe the dataset: number of rows and columns, each column's type and role, the date "
    "coverage and a data-quality summary (missing cells, duplicate rows)."
)


class DatasetOverviewParams(StrictParams):
    pass


def run(params: DatasetOverviewParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    frame = ctx.frame
    rows = len(frame)
    columns = [
        {
            "name": c.column_name,
            "type": c.inferred_type,
            "role": effective_role(c),
            "needs_confirmation": c.confirmed_role is None and c.needs_confirmation,
            "missing": int(frame[c.column_name].isna().sum()),
            "distinct": int(frame[c.column_name].nunique(dropna=True)),
            **({"derived": True} if c.is_derived else {}),
        }
        for c in ctx.data.columns
        if c.column_name in frame.columns
    ]
    try:
        date_column(ctx.data)
    except ParameterError:
        coverage = None
        resolved = None
    else:
        resolved = resolve_range(ctx, None)
        coverage = (
            {"column": resolved.column, "start": resolved.data_start, "end": resolved.data_end}
            if resolved is not None
            else None
        )
    derived = {c.column_name for c in ctx.data.columns if c.is_derived}
    own = [name for name in frame.columns if name not in derived]
    data = {
        "row_count": rows,
        "column_count": len(columns),
        **({"derived_column_count": len(derived & set(frame.columns))} if derived else {}),
        "columns": columns,
        "date_coverage": coverage,
        "missing_cells": int(frame[own].isna().sum().sum()),
        "duplicate_rows": int(frame.duplicated().sum()) if rows else 0,
    }
    out = Outcome(data=data, rows_used=rows, chart=choose_chart("other"), date_range=resolved)
    return build_result(NAME, ctx, started, out)
