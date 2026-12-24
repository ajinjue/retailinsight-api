"""Every tool result matches eval/answer_key.json on the demo dataset.

The key is computed independently by scripts/compute_answer_key.py (plain pandas, never
app/analytics) and rounded to 6 decimals, so floats are compared with abs=1e-6.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from eval.items import QUESTIONS, parse
from eval.scoring import EXTRACTORS
from tests.analytics.helpers import ROOT, call, dataset, demo
from tests.enrich_helpers import demo_eval_enriched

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


def test_the_key_covers_30_questions_and_every_tool() -> None:
    supported = [item for item in ITEMS if "dataset" not in item]
    assert len(supported) == 30
    assert [item["id"] for item in ITEMS if "dataset" in item] == [
        "E02",
        "E03",
        "E04",
        "E05",
        "E08",
    ]
    assert {item["dataset"] for item in ITEMS if "dataset" in item} == {"demo_enriched"}
    assert KEY["anchor_date"] == "2026-11-30"
    tools = {item["tool"] for item in ITEMS}
    assert len(tools) == 10
    assert all(
        sum(item["tool"] == t for item in ITEMS) >= 2
        for t in tools - {"dataset_overview", "missingness_report", "duplicate_report"}
    )


@pytest.mark.parametrize("item", ITEMS, ids=[item["id"] for item in ITEMS])
def test_tool_result_matches_the_answer_key(item: dict[str, Any]) -> None:
    if item.get("dataset") == "demo_enriched":
        enriched = demo_eval_enriched()
        ctx = dataset(enriched.frame, enriched.columns)
    else:
        ctx = demo()
    result = call(item["tool"], ctx, **item["params"])
    expected = item["expected"]
    assert EXTRACTORS[item["tool"]](result, expected) == approx(expected), item["question"]


def test_questions_file_matches_the_answer_key() -> None:
    questions = {q["id"]: q for q in parse(QUESTIONS.read_text(encoding="utf-8"))}
    for item in ITEMS:
        question = questions[item["id"]]
        assert question["category"] == ("enrichment" if "dataset" in item else "supported")
        assert question.get("dataset", "demo") == item.get("dataset", "demo")
        assert question["expected_tool"] == item["tool"]
        assert question["expected_params"] == item["params"]
        assert question["question"] == item["question"]
        assert question["answer_key"] == item["id"]
    # Every other item linked to the key asks the same parameters as its key entry.
    by_id = {item["id"]: item for item in ITEMS}
    for question in questions.values():
        key_id = question.get("answer_key")
        if key_id and question["id"] != key_id:
            assert question["expected_tool"] == by_id[key_id]["tool"], question["id"]
            assert question["expected_params"] == by_id[key_id]["params"], question["id"]
