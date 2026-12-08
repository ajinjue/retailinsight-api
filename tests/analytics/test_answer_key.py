"""Every tool result matches eval/answer_key.json on the demo dataset.

The key is computed independently by scripts/compute_answer_key.py (plain pandas, never
app/analytics) and rounded to 6 decimals, so floats are compared with abs=1e-6.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from app.analytics.contract import ToolResult
from tests.analytics.helpers import ROOT, call, demo

KEY = json.loads((ROOT / "eval" / "answer_key.json").read_text(encoding="utf-8"))
ITEMS = KEY["items"]
TOLERANCE = 1e-6


def approx(value: Any) -> Any:
    if isinstance(value, float):
        return pytest.approx(value, abs=TOLERANCE, rel=1e-12)
    if isinstance(value, dict):
        return {k: approx(v) for k, v in value.items()}
    if isinstance(value, list):
        return [approx(v) for v in value]
    return value


def pick(rows: list[dict[str, Any]], fields: list[str]) -> list[dict[str, Any]]:
    return [{f: r.get(f) for f in fields} for r in rows]


Extractor = Callable[[ToolResult, dict[str, Any]], dict[str, Any]]


def _aggregate(result: ToolResult, expected: dict[str, Any]) -> dict[str, Any]:
    return {"value": result.data["value"], "row_count_used": result.row_count_used}


def _compare(result: ToolResult, expected: dict[str, Any]) -> dict[str, Any]:
    data = result.data
    found = {
        "value_a": data["period_a"]["value"],
        "value_b": data["period_b"]["value"],
        "change": data["change"],
        "pct_change": data["pct_change"],
    }
    if "rows" in expected:
        found["rows"] = pick(data["rows"], list(expected["rows"][0]))
    return found


def _series(result: ToolResult, expected: dict[str, Any]) -> dict[str, Any]:
    data = result.data
    summary = {k: data["summary"][k] for k in expected["summary"]}
    return {"rows": pick(data["rows"], list(expected["rows"][0])), "summary": summary}


def _outliers(result: ToolResult, expected: dict[str, Any]) -> dict[str, Any]:
    flagged = pick(result.data["flagged"], ["key", "value", "direction"])
    return {"bounds": result.data["bounds"], "flagged": sorted(flagged, key=lambda r: r["key"])}


def _overview(result: ToolResult, expected: dict[str, Any]) -> dict[str, Any]:
    data = result.data
    return {
        "row_count": data["row_count"],
        "column_count": data["column_count"],
        "date_start": data["date_coverage"]["start"],
        "date_end": data["date_coverage"]["end"],
        "missing_cells": data["missing_cells"],
        "duplicate_rows": data["duplicate_rows"],
    }


def _missingness(result: ToolResult, expected: dict[str, Any]) -> dict[str, Any]:
    found = {c["column"]: c["missing"] for c in result.data["columns"]}
    order = [c["column"] for c in expected["columns"]]
    return {"columns": [{"column": name, "missing": found[name]} for name in order]}


def _ranked(result: ToolResult, expected: dict[str, Any]) -> dict[str, Any]:
    return {"rows": pick(result.data["rows"], list(expected["rows"][0]))}


def _fields(result: ToolResult, expected: dict[str, Any]) -> dict[str, Any]:
    return {k: result.data[k] for k in expected}


EXTRACTORS: dict[str, Extractor] = {
    "aggregate_metric": _aggregate,
    "compare_periods": _compare,
    "time_series_summary": _series,
    "outlier_check": _outliers,
    "dataset_overview": _overview,
    "missingness_report": _missingness,
    "group_by_dimension": _ranked,
    "top_bottom_n": _ranked,
    "correlation_check": _fields,
    "duplicate_report": _fields,
}


def test_the_key_covers_30_questions_and_every_tool() -> None:
    assert len(ITEMS) == 30
    assert KEY["anchor_date"] == "2026-11-30"
    tools = {item["tool"] for item in ITEMS}
    assert len(tools) == 10
    assert all(
        sum(item["tool"] == t for item in ITEMS) >= 2
        for t in tools - {"dataset_overview", "missingness_report", "duplicate_report"}
    )


@pytest.mark.parametrize("item", ITEMS, ids=[item["id"] for item in ITEMS])
def test_tool_result_matches_the_answer_key(item: dict[str, Any]) -> None:
    result = call(item["tool"], demo(), **item["params"])
    expected = item["expected"]
    assert EXTRACTORS[item["tool"]](result, expected) == approx(expected), item["question"]


def _questions() -> dict[str, dict[str, Any]]:
    """eval/questions.yaml items by id (simple "key: value" lines; params in JSON flow style)."""
    items: dict[str, dict[str, Any]] = {}
    current: dict[str, Any] = {}
    text = (ROOT / "eval" / "questions.yaml").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("- id: "):
            current = {"id": line[len("- id: ") :]}
            items[current["id"]] = current
        elif line.startswith("  ") and ": " in line:
            field, value = line.strip().split(": ", 1)
            current[field] = json.loads(value) if value[:1] in '{["' else value
    return items


def test_questions_file_matches_the_answer_key() -> None:
    questions = _questions()
    for item in ITEMS:
        question = questions[item["id"]]
        assert question["category"] == "supported"
        assert question["expected_tool"] == item["tool"]
        assert question["expected_params"] == item["params"]
        assert question["question"] == item["question"]
        assert question["answer_key"] == item["id"]
    others = [q for q in questions.values() if q["category"] != "supported"]
    assert {q["expected_tool"] for q in others} == {"ask_clarification", "report_unsupported"}
