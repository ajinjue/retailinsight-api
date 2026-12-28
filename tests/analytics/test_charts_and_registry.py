"""Chart selection rules (PRD 10.7) and the tool registry (the allowlist, PRD 10.2)."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from app.analytics.charts import choose_chart
from app.analytics.params import ParameterError
from app.analytics.registry import TOOLS, run_tool
from tests.analytics.helpers import manual, small

PRD_TOOLS = [
    "dataset_overview",
    "missingness_report",
    "duplicate_report",
    "aggregate_metric",
    "group_by_dimension",
    "top_bottom_n",
    "time_series_summary",
    "compare_periods",
    "correlation_check",
    "outlier_check",
]


@pytest.mark.parametrize(
    ("shape", "kwargs", "chart"),
    [
        ("value", {}, "kpi"),
        ("comparison", {}, "kpi"),
        ("time_series", {"categories": 2}, "line"),
        ("time_series", {"categories": 1}, "table"),  # one point: never a one-point line
        ("time_series", {}, "table"),
        ("two_numeric", {}, "scatter"),
        ("categories", {"categories": 1}, "table"),  # one row: never a single bar
        ("categories", {"categories": 1, "share_requested": True}, "table"),  # nor a donut
        ("categories", {"categories": 2}, "bar"),
        ("categories", {"categories": 2, "share_requested": True}, "donut"),
        ("categories", {"categories": 15}, "bar"),
        ("categories", {"categories": 16}, "table"),
        ("categories", {"categories": 0}, "table"),
        ("categories", {"categories": 6, "share_requested": True}, "donut"),
        ("categories", {"categories": 7, "share_requested": True}, "bar"),
        ("categories", {"categories": 6}, "bar"),  # share only when asked
        ("other", {}, "table"),
    ],
)
def test_chart_rules(shape: Any, kwargs: dict[str, Any], chart: str) -> None:
    assert choose_chart(shape, **kwargs).type == chart


def test_a_single_row_table_keeps_the_chart_keys() -> None:
    """The table and its CSV export name the same columns a chart would have."""
    for shape in ("categories", "time_series"):
        spec = choose_chart(shape, categories=1, x="key", y="value")  # type: ignore[arg-type]
        assert (spec.type, spec.x, spec.y) == ("table", "key", "value")


def test_bars_are_horizontal_and_sorted() -> None:
    spec = choose_chart("categories", categories=3, x="key", y="value")
    assert (spec.orientation, spec.sorted, spec.x, spec.y) == ("horizontal", True, "key", "value")


def test_registry_is_exactly_the_prd_tool_list() -> None:
    assert sorted(TOOLS) == sorted(PRD_TOOLS)
    assert all(spec.name == name and spec.description for name, spec in TOOLS.items())
    with pytest.raises(TypeError):
        TOOLS["shell"] = TOOLS["aggregate_metric"]  # type: ignore[index]


def test_unknown_tools_are_refused() -> None:
    for name in ("ask_clarification", "eval", "__import__", ""):
        with pytest.raises(ParameterError, match="unknown tool"):
            run_tool(name, {}, small())


def test_invalid_arguments_name_fields_never_values() -> None:
    with pytest.raises(ParameterError) as caught:
        run_tool(
            "aggregate_metric",
            {"metric": {"column": "sales", "agg": "DROP TABLE"}, "extra": "<script>"},
            small(),
        )
    message = caught.value.message
    assert "metric.agg" in message and "extra" in message
    assert "DROP TABLE" not in message and "<script>" not in message
    assert caught.value.status_code == 422


def _objects(schema: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(schema, dict):
        if schema.get("type") == "object" or "properties" in schema:
            found.append(schema)
        for value in schema.values():
            found.extend(_objects(value))
    elif isinstance(schema, list):
        for value in schema:
            found.extend(_objects(value))
    return found


@pytest.mark.parametrize("name", PRD_TOOLS)
def test_tool_schemas_are_strict(name: str) -> None:
    schema = TOOLS[name].input_schema()
    objects = _objects(schema)
    assert objects
    assert all(o.get("additionalProperties") is False for o in objects if "properties" in o)
    if name not in ("dataset_overview", "missingness_report", "duplicate_report"):
        assert "required" in schema


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\n", "\x1b", "\u200b"])
def test_column_names_in_tool_errors_carry_no_hidden_characters(separator: str) -> None:
    """A dataset column name with a line separator never reaches a tool's error message."""
    name = f"amount{separator}injected"
    frame = pd.DataFrame({name: [1.5, 2.5], "units": [1, 2]})
    ctx = manual(frame, {name: "decimal", "units": "integer"})
    with pytest.raises(ParameterError) as refused:
        run_tool(
            "group_by_dimension",
            {"dimension": name, "metric": {"column": "units", "agg": "sum"}},
            ctx,
        )
    message = refused.value.message
    assert separator not in message
    assert "'amountinjected' is decimal" in message
