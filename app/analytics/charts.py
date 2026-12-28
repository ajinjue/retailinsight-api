"""Deterministic chart selection (PRD 10.7). The chart type never comes from the LLM.

| Result shape                                   | Chart                            |
| Single value or two-period comparison          | KPI card                         |
| Time series with 2 or more points              | Line chart                       |
| 2 to 15 categories                             | Horizontal bar chart (sorted)    |
| Share of total with 2 to 6 categories          | Donut (only when share is asked) |
| Two numeric columns                            | Scatter plot                     |
| One category or one time point                 | Table                            |
| Anything else                                  | Table                            |

A single bar, a one-slice donut or a one-point line is never drawn, for any tool (owner
decision 2026-12-28). The table keeps x and y so the table and its export name the same
columns as a chart would.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

MAX_BAR_CATEGORIES = 15
MAX_DONUT_CATEGORIES = 6
MIN_CHART_ROWS = 2  # fewer rows (one category, one time point) are shown as a table

ChartType = Literal["kpi", "line", "bar", "donut", "scatter", "table"]
ResultShape = Literal["value", "comparison", "time_series", "categories", "two_numeric", "other"]


class ChartSpec(BaseModel):
    """What to draw; x and y name keys of the result rows (data), never display strings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: ChartType
    x: str | None = None
    y: str | None = None
    orientation: Literal["horizontal", "vertical"] | None = None
    sorted: bool = False


def choose_chart(
    shape: ResultShape,
    *,
    categories: int = 0,
    share_requested: bool = False,
    x: str | None = None,
    y: str | None = None,
) -> ChartSpec:
    """The chart for a result shape. categories is the number of rows the chart would draw:
    categories for "categories", time points for "time_series"."""
    if shape in ("value", "comparison"):
        return ChartSpec(type="kpi")
    if shape == "two_numeric":
        return ChartSpec(type="scatter", x=x, y=y)
    if shape in ("time_series", "categories"):
        return _rows_chart(shape, categories, share_requested=share_requested, x=x, y=y)
    return ChartSpec(type="table")


def _rows_chart(
    shape: ResultShape, rows: int, *, share_requested: bool, x: str | None, y: str | None
) -> ChartSpec:
    """A line, bar or donut drawn from rows; one row (or none) is a table, never one bar."""
    if rows < MIN_CHART_ROWS:
        return ChartSpec(type="table", x=x, y=y)
    if shape == "time_series":
        return ChartSpec(type="line", x=x, y=y, orientation="vertical")
    if share_requested and rows <= MAX_DONUT_CATEGORIES:
        return ChartSpec(type="donut", x=x, y=y)
    if rows <= MAX_BAR_CATEGORIES:
        return ChartSpec(type="bar", x=x, y=y, orientation="horizontal", sorted=True)
    return ChartSpec(type="table")
