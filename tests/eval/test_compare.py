"""eval/compare.py: complete full runs are compared; incomplete and subset runs are only
listed and labelled; every rate shows the questions behind it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval import compare
from eval.items import answer_key_hash, questions_hash
from eval.report import NOTE, SCORING_VERSION
from tests.eval.synthetic import synthetic_run


@pytest.fixture(scope="module")
def records(tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    out = tmp_path_factory.mktemp("cmp") / "r.json"
    synthetic_run(out, ("S01", "A01", "U02", "E05"))
    return json.loads(out.read_text(encoding="utf-8"))["records"]


def _write(folder: Path, name: str, records: list[dict[str, Any]], **meta: Any) -> None:
    base = {
        "model": "claude-haiku-5-5",
        "effort": "medium",
        "prompt_version": "v5",
        "synthetic": False,  # a stand-in for a real run, only inside tmp_path
        "complete": True,
        "scope": "full",
        "filter": None,
        "stop_reason": None,
        "questions_sha256": questions_hash(),
        "answer_key_sha256": answer_key_hash(),
        "scoring_version": SCORING_VERSION,
    }
    data = {"meta": {**base, **meta}, "records": records}
    (folder / name).write_text(json.dumps(data), encoding="utf-8")


def test_full_runs_are_compared_and_others_are_labelled(
    tmp_path: Path, records: list[dict[str, Any]]
) -> None:
    _write(tmp_path, "a_full.json", records)
    _write(tmp_path, "b_full.json", records, model="claude-opus-5-5")
    _write(tmp_path, "c_partial.json", records[:1], complete=False, stop_reason="--max-cost US$2")
    _write(tmp_path, "d_smoke.json", records[:3], scope="subset", filter="smoke")
    text = compare.build(tmp_path)
    table = text.split("## Subset runs")[0]
    assert "claude-haiku-5-5 / medium / v5" in table and "claude-opus-5-5 / medium / v5" in table
    assert "c_partial.json" not in table and "d_smoke.json" not in table
    assert "| `c_partial.json` |" in text and "INCOMPLETE: --max-cost US$2" in text
    assert "| `d_smoke.json` |" in text and "subset (smoke)" in text
    assert NOTE in text
    assert "| Clarification (ambiguous) | 85% | 100% (1/1) | 100% (1/1) |" in table
    assert "| Category enrichment (pass rate) | - | n/a (0 questions) |" in table
    assert "| Skipped (phase 6, never counted as passed) | - | 1 | 1 |" in table


def test_with_no_runs_it_says_so(tmp_path: Path) -> None:
    assert "No complete full run yet" in compare.build(tmp_path)


def test_an_unreadable_file_is_listed_not_fatal(
    tmp_path: Path, records: list[dict[str, Any]]
) -> None:
    _write(tmp_path, "a_full.json", records)
    (tmp_path / "b_cut.json").write_text('{"meta": {"model"', encoding="utf-8")
    text = compare.build(tmp_path)
    assert "## Unreadable result files" in text and "`b_cut.json`" in text
    assert "claude-haiku-5-5 / medium / v5" in text


def test_measured_costs_never_come_from_a_subset_run(
    tmp_path: Path, records: list[dict[str, Any]]
) -> None:
    from eval.costs import estimate
    from eval.items import read_items, select

    _write(tmp_path, "smoke.json", records, scope="subset", filter="smoke", model="claude-opus-5-5")
    est = estimate(
        select(read_items(), "S01,A01"),
        "claude-opus-5-5",
        "medium",
        results_dir=tmp_path,
        prompt_version="v5",
    )
    assert est.source == "assumptions"


def test_runs_on_other_inputs_are_listed_as_not_comparable(
    tmp_path: Path, records: list[dict[str, Any]]
) -> None:
    _write(tmp_path, "a_current.json", records)
    _write(tmp_path, "b_old_questions.json", records, questions_sha256="0" * 64)
    _write(tmp_path, "c_no_key_hash.json", records, answer_key_sha256=None)
    _write(tmp_path, "d_old_scoring.json", records, scoring_version=2)
    text = compare.build(tmp_path)
    table = text.split("## Subset runs")[0].split("## Model comparison")[1]
    assert "`a_current.json`" in table
    for name in ("b_old_questions", "c_no_key_hash", "d_old_scoring"):
        assert f"`{name}.json`" not in table
    stale = text.split("## Not comparable")[1]
    assert "| `b_old_questions.json` |" in stale and "another questions file" in stale
    assert "answer key not recorded (before scoring version 3)" in stale
    assert f"scoring version 2, current {SCORING_VERSION}" in stale
    assert "Date rule change (owner decision, 2026-12-16)" in text
