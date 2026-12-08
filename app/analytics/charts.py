"""Deterministic chart selection (PRD 10.7). The chart type never comes from the LLM.

| Result shape                                   | Chart                            |
| Single value or two-period comparison          | KPI card                         |
| Time series                                    | Line chart                       |
| Categories <= 15                               | Horizontal bar chart (sorted)    |
| Share of total with <= 6 categories            | Donut (only when share is asked) |
| Two numeric columns                            | Scatter plot                     |
| Anything else                                  | Table                            |
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

MAX_BAR_CATEGORIES = 15
MAX_DONUT_CATEGORIES = 6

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
    """The chart for a result shape; categories is the number of rows for categorical shapes."""
    if shape in ("value", "comparison"):
        return ChartSpec(type="kpi")
    if shape == "time_series":
        return ChartSpec(type="line", x=x, y=y, orientation="vertical")
    if shape == "two_numeric":
        return ChartSpec(type="scatter", x=x, y=y)
    if shape == "categories" and categories > 0:
        if share_requested and categories <= MAX_DONUT_CATEGORIES:
            return ChartSpec(type="donut", x=x, y=y)
        if categories <= MAX_BAR_CATEGORIES:
            return ChartSpec(type="bar", x=x, y=y, orientation="horizontal", sorted=True)
    return ChartSpec(type="table")
