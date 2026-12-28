"""No chart with a single bar, slice or point, for any tool (owner decision 2026-12-28).

choose_chart (app/analytics/charts.py) enforces it; these tests run every tool that can
return categories or a time series on data that gives exactly one row, through the registry,
and check the answer still shows that row in its table and CSV export.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pandas as pd
import pytest

from app.analytics.contract import ToolContext, ToolResult
from app.analytics.registry import TOOLS
from app.presentation.format import present
from app.presentation.table_export import shown_table
from tests.analytics.helpers import call, manual, sales, small

UNITS = {"column": "units", "agg": "sum"}
STORE_A = [{"column": "store", "op": "eq", "value": "A"}]
DRAWN = ("bar", "donut", "line")

# Tools whose chart is drawn from rows (categories or time points), and the others.
ROW_CHART_TOOLS = {
    "group_by_dimension",
    "top_bottom_n",
    "compare_periods",
    "missingness_report",
    "outlier_check",
    "time_series_summary",
}
OTHER_TOOLS = {"aggregate_metric", "correlation_check", "dataset_overview", "duplicate_report"}


def one_month() -> ToolContext:
    days = [date(2024, 3, 1) + timedelta(days=i) for i in range(5)]
    frame = pd.DataFrame({"day": days, "units": [5, 6, 7, 8, 9]})
    return manual(frame, {"day": "date", "units": "integer"})


def one_day() -> ToolContext:
    frame = pd.DataFrame({"day": [date(2024, 3, 1)] * 2, "units": [5, 6]})
    return manual(frame, {"day": "date", "units": "integer"})


def one_missing_column() -> ToolContext:
    frame = pd.DataFrame({"shop": ["a", None, "c"], "units": [1, 2, 3]})
    return manual(frame, {"shop": "category", "units": "integer"})


FEB = {"start": "2024-02-01", "end": "2024-02-29"}
JAN = {"start": "2024-01-01", "end": "2024-01-31"}
MARCH_1 = {"start": "2024-03-01", "end": "2024-03-01"}

CASES: list[tuple[str, str, Callable[[], ToolContext], dict[str, Any]]] = [
    (
        "group, one group",
        "group_by_dimension",
        small,
        {"metric": sales(), "dimension": "store", "filters": STORE_A},
    ),
    (
        "group, one group, share",
        "group_by_dimension",
        small,
        {"metric": sales(), "dimension": "store", "filters": STORE_A, "share": True},
    ),
    ("top 1", "top_bottom_n", small, {"metric": sales(), "dimension": "store", "n": 1}),
    (
        "top 5 of one group",
        "top_bottom_n",
        small,
        {"metric": sales(), "dimension": "store", "n": 5, "filters": STORE_A},
    ),
    (
        "compare by one group",
        "compare_periods",
        small,
        {
            "metric": UNITS,
            "period_a": FEB,
            "period_b": JAN,
            "dimension": "store",
            "filters": STORE_A,
        },
    ),
    ("one column missing", "missingness_report", one_missing_column, {}),
    (
        "outlier, one group",
        "outlier_check",
        small,
        {"metric": UNITS, "dimension": "store", "filters": STORE_A},
    ),
    ("series, one month", "time_series_summary", one_month, {"metric": UNITS, "grain": "month"}),
    ("outlier, one month", "outlier_check", one_month, {"metric": UNITS, "grain": "month"}),
    (
        "outlier focus, no history",
        "outlier_check",
        one_day,
        {"metric": UNITS, "grain": "day", "date_range": MARCH_1},
    ),
]


def run(tool: str, ctx: Callable[[], ToolContext], arguments: dict[str, Any]) -> ToolResult:
    return call(tool, ctx(), **arguments)


def drawn_rows(result: ToolResult) -> list[Any]:
    data = result.data
    key = "values" if result.tool_name == "outlier_check" else "rows"
    if result.tool_name == "missingness_report":
        return [c for c in data["columns"] if c["missing"]]
    return list(data[key])


def test_every_tool_is_classified() -> None:
    """A new tool fails here until it is added to the cases above or to OTHER_TOOLS."""
    assert ROW_CHART_TOOLS.isdisjoint(OTHER_TOOLS)
    assert set(TOOLS) == ROW_CHART_TOOLS | OTHER_TOOLS
    assert {tool for _, tool, _, _ in CASES} == ROW_CHART_TOOLS


@pytest.mark.parametrize(("name", "tool", "ctx", "arguments"), CASES, ids=[c[0] for c in CASES])
def test_one_row_is_a_table_never_a_single_bar_or_point(
    name: str, tool: str, ctx: Callable[[], ToolContext], arguments: dict[str, Any]
) -> None:
    result = run(tool, ctx, arguments)
    assert result.status == "ok", name
    assert len(drawn_rows(result)) == 1, name
    assert result.chart_spec.type == "table", name


@pytest.mark.parametrize(("name", "tool", "ctx", "arguments"), CASES, ids=[c[0] for c in CASES])
def test_the_one_row_is_in_the_shown_table_and_the_csv(
    name: str, tool: str, ctx: Callable[[], ToolContext], arguments: dict[str, Any]
) -> None:
    result = run(tool, ctx, arguments)
    types = {c.column_name: c.inferred_type for c in ctx().data.columns}
    shown = present(result, "en-CA", "CAD", types)
    # missingness_report's table lists every column, the one with missing values included.
    expected = len(result.data["columns"]) if tool == "missingness_report" else 1
    for raw in (False, True):
        table = shown_table(shown, raw=raw)
        assert table is not None, name
        assert len(table.rows) == expected, (name, raw, table)


def test_two_groups_still_draw_a_bar() -> None:
    result = call("top_bottom_n", small(), metric=sales(), dimension="store", n=2)
    assert result.chart_spec.type == "bar"


# ----- outlier_check: the one value is shown whether it is flagged or not -----


def test_a_lone_outlier_value_is_never_flagged_and_its_table_says_no() -> None:
    result = call("outlier_check", small(), metric=UNITS, dimension="store", filters=STORE_A)
    assert result.data["flagged"] == []
    assert [w.count for w in result.warnings if w.code == "too_few_values"] == [1]
    table = shown_table(present(result, "en-CA", "CAD", {}))
    assert table is not None
    assert table.headings[-1] == "Unusual?"
    assert [row[0] for row in table.rows] == ["A"]
    assert table.rows[0][-1] == "No"


def test_a_flagged_asked_day_keeps_its_row_and_its_line() -> None:
    """The flagged case: a single asked day against enough history is flagged, drawn as a line
    with its history and listed in the table as unusual."""
    days = [date(2024, 3, 1) + timedelta(days=i) for i in range(29)]
    frame = pd.DataFrame({"day": days, "units": [10] * 14 + [11] * 14 + [500]})
    ctx = manual(frame, {"day": "date", "units": "integer"})
    asked = {"start": "2024-03-29", "end": "2024-03-29"}
    result = call("outlier_check", ctx, metric=UNITS, grain="day", date_range=asked)
    assert result.chart_spec.type == "line"
    assert [(r["key"], r["direction"]) for r in result.data["flagged"]] == [("2024-03-29", "high")]
    table = shown_table(present(result, "en-CA", "CAD", {"day": "date"}))
    assert table is not None
    assert any("High" in row for row in table.rows)
