"""eval/costs.py: every paid call is in the estimate, and the dry run warns about $2."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from eval.costs import describe, estimate, prompt_sizes, question_cost
from eval.items import read_items, select
from tests.eval.synthetic import as_skipped


def test_skipped_items_cost_nothing_and_answers_cost_more_than_controls() -> None:
    items = {i.id: i for i in as_skipped(read_items())}
    prompts = prompt_sizes()
    assert question_cost(items["E05"], "claude-opus-5-5", "medium", prompts, high=True) == 0
    answer = question_cost(items["S01"], "claude-opus-5-5", "medium", prompts, high=False)
    control = question_cost(items["A01"], "claude-opus-5-5", "medium", prompts, high=False)
    assert answer > control > 0


def test_french_variants_and_follow_ups_are_counted() -> None:
    items = read_items()
    est = estimate(items, "claude-opus-5-5", "medium")
    assert (est.scored, est.french, est.skipped, est.paid_questions) == (71, 4, 0, 75)
    skipped = estimate(as_skipped(items), "claude-opus-5-5", "medium")
    assert (skipped.scored, skipped.skipped, skipped.paid_questions) == (70, 1, 74)
    without_french = estimate(
        [i for i in items if not i.french_variant], "claude-opus-5-5", "medium"
    )
    assert est.typical > without_french.typical
    f01 = estimate(select(items, "F01"), "claude-opus-5-5", "medium")
    s09 = estimate(select(items, "S09"), "claude-opus-5-5", "medium")
    assert f01.typical > s09.typical  # the earlier turn is in the routing context


def test_retries_are_in_the_estimate() -> None:
    est = estimate(select(read_items(), "A01"), "claude-opus-5-5", "medium")
    prompts = prompt_sizes()
    one_call = question_cost(
        select(read_items(), "A01")[0], "claude-opus-5-5", "medium", prompts, high=False
    )
    assert est.typical >= one_call.quantize(Decimal("0.0001"))
    assert est.high > est.typical


def test_a_full_opus_run_warns_and_suggests_a_limit() -> None:
    est = estimate(read_items(), "claude-opus-5-5", "medium")
    lines = describe(est, Decimal("2.00"))
    assert any(line.startswith("WARNING: this run could pass --max-cost US$2.00") for line in lines)
    margin = 2 * max(est.per_question_high.values())
    assert est.suggested_max_cost() >= est.high + margin
    haiku = estimate(read_items(), "claude-haiku-5-5", "medium")
    assert not any("WARNING" in line for line in describe(haiku, Decimal("2.00")))


def test_measured_costs_replace_the_assumptions(tmp_path: Path) -> None:
    records = [
        {
            "expected_tool": "aggregate_metric",
            "status": "passed",
            "telemetry": {"cost_usd": "0.10"},
        },
        {
            "expected_tool": "ask_clarification",
            "status": "passed",
            "telemetry": {"cost_usd": "0.02"},
        },
    ]
    meta = {
        "complete": True,
        "scope": "full",
        "synthetic": False,
        "model": "claude-opus-5-5",
        "effort": "medium",
        "prompt_version": "v5",
    }
    (tmp_path / "run.json").write_text(json.dumps({"meta": meta, "records": records}), "utf-8")
    est = estimate(
        select(read_items(), "S01,A01"),
        "claude-opus-5-5",
        "medium",
        results_dir=tmp_path,
        prompt_version="v5",
    )
    assert est.source == "run.json" and est.typical == Decimal("0.12")
