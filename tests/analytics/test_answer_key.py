"""Every tool result matches eval/answer_key.json on the demo dataset.

The key is computed independently by scripts/compute_answer_key.py (plain pandas, never
app/analytics) and rounded to 6 decimals, so floats are compared with abs=1e-6.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import date
from typing import Any

import pytest

from eval.clock import EVAL_TODAY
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


def test_the_key_covers_35_questions_and_every_tool() -> None:
    supported = [item for item in ITEMS if "dataset" not in item]
    assert len(supported) == 35  # 34 supported and F06 (P02's button, clicked)
    assert [item["id"] for item in ITEMS if "dataset" in item] == [
        "E02",
        "E03",
        "E04",
        "E05",
        "E08",
    ]
    assert {item["dataset"] for item in ITEMS if "dataset" in item} == {"demo_enriched"}
    # Relative periods are the real calendar: the key counts from the evaluation's day.
    assert (KEY["data_end"], KEY["today"]) == ("2026-11-30", EVAL_TODAY.isoformat())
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
    # As the evaluation runs it: relative periods count back from the day it is asked on.
    today = date.fromisoformat(item.get("today", KEY["today"]))
    ctx = dataclasses.replace(ctx, anchor="today", today=today)
    result = call(item["tool"], ctx, **item["params"])
    expected = item["expected"]
    assert EXTRACTORS[item["tool"]](result, expected) == approx(expected), item["question"]


def test_questions_file_matches_the_answer_key() -> None:
    questions = {q["id"]: q for q in parse(QUESTIONS.read_text(encoding="utf-8"))}
    for item in ITEMS:
        question = questions[item["id"]]
        category = "follow_up" if question.get("previous") else "supported"
        assert question["category"] == ("enrichment" if "dataset" in item else category)
        assert question.get("today") == item.get("today")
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


def test_the_key_script_and_the_evaluation_share_one_day() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "compute_answer_key", ROOT / "scripts" / "compute_answer_key.py"
    )
    assert spec is not None and spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert script.TODAY == EVAL_TODAY
    questions = {q["id"]: q for q in parse(QUESTIONS.read_text(encoding="utf-8"))}
    named = {k: v.isoformat() for k, v in script.ITEM_TODAY.items()}
    assert named == {k: q["today"] for k, q in questions.items() if "today" in q and k in named}
