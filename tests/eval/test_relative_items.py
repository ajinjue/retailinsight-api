"""The relative-period items (owner decision 2026-12-28) through the real orchestrator with
scripted replies (free): each is asked on its own pinned day, the answers match the key, and
the no_data items pass only with the app's own reply and exactly the expected button."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval.evaluate import reply_verdict
from eval.items import read_items, select
from tests.eval.synthetic import synthetic_run

IDS = ("P01", "P02", "P03", "P04", "P05", "F06", "F07", "P02-FR")


@pytest.fixture(scope="module")
def records(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    out: Path = tmp_path_factory.mktemp("relative") / "run.json"
    synthetic_run(out, IDS)
    data = json.loads(out.read_text(encoding="utf-8"))
    return {r["id"]: r for r in data["records"]}


def test_every_relative_item_passes_with_the_expected_behaviour(
    records: dict[str, dict[str, Any]],
) -> None:
    failed = {i: r["reasons"] for i, r in records.items() if r["status"] != "passed"}
    assert failed == {}


def test_the_answers_use_the_days_each_item_is_asked_on(
    records: dict[str, dict[str, Any]],
) -> None:
    assert records["P01"]["routing"]["numbers_ok"] and records["P05"]["routing"]["numbers_ok"]
    # P05: the expected parameters are the quarters cut to the days with data (a live routing
    # of this quarter so far is cut to them by the app: tests/ai/test_orchestrator_relative.py).
    assert records["P05"]["parameters"]["period_a"] == {"start": "2026-10-01", "end": "2026-11-30"}
    assert records["P05"]["routing"]["params"] == "strict"


def test_the_no_data_items_show_the_button_and_no_number(
    records: dict[str, dict[str, Any]],
) -> None:
    for item_id in ("P02", "P04", "P02-FR"):
        record = records[item_id]
        assert record["kind"] == "clarification"
        assert record["checks"] == {"tool": True, "kind": True, "button": True, "no_figure": True}


def test_a_wrong_button_or_a_number_fails() -> None:
    [item] = select(read_items(), "P02")
    record = {"routed_tool": "compare_periods", "kind": "clarification"}
    other = {"clarification": {"question": "No data.", "options": ["November 2026 (latest month)"]}}
    assert reply_verdict(item, dict(record), other) == ["button"]
    figure = {
        "clarification": {
            "question": "Sales were $1.00.",
            "options": ["Compare November 2026 with October 2026"],
        }
    }
    assert reply_verdict(item, dict(record), figure) == ["no_figure"]


def test_a_new_question_after_the_click_runs_on_all_the_data(
    records: dict[str, dict[str, Any]],
) -> None:
    # F07 follows F06 (the click on P02's button): no date range, after the one retry.
    record = records["F07"]
    assert record["status"] == "passed" and record["routing"]["params"] == "strict"
    assert "date_range" not in (record["parameters"] or {})
    assert record["telemetry"]["validation_retries"] == 1
