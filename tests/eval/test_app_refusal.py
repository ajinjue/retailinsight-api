"""Scoring version 4: U05 counts the app's own refusal of a period outside the data (TD-057).

Scripted replies (free, never written to eval/results/): routing calls aggregate_metric for
December 2027 on the demo data (which ends 2026-11-30), so the app answers by itself. The
same question answered with "$0.00", or a refusal that does not name the covered dates,
still fails. Draft texts are saved in the record (owner, 2026-12-16).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest

from app.ai.client import ClaudeClient
from app.ai.tool_schemas import encode_arguments
from app.ai.tools import wire_tools
from eval.evaluate import run_item
from eval.items import Item, answer_key, read_items
from eval.report import SCORING_VERSION
from eval.rescore import ROOT, rescore_record
from eval.run_eval import Worlds
from eval.scoring import app_refusal, date_coverage
from eval.scripted import reply_body
from eval.world import ScriptedTransport, World, claude_client, eval_settings
from tests.eval.synthetic import EFFORT, MODEL

DECEMBER_2027 = {
    "metric": {"column": "sales_amount", "agg": "sum"},
    "date_range": {"start": "2027-12-01", "end": "2027-12-31"},
}
COVERAGE = (date(2025, 6, 1), date(2026, 11, 30))


@pytest.fixture
def worlds() -> Iterator[Worlds]:
    made = Worlds(eval_settings(model=MODEL, effort=EFFORT))
    yield made
    made.close()


def item(item_id: str) -> Item:
    return next(i for i in read_items() if i.id == item_id)


def routing_to(tool: str, params: dict[str, Any], draft: str | None = None) -> Any:
    arguments = encode_arguments(wire_tools()[tool], params)

    def make(_item: Item, world: World) -> ClaudeClient:
        def respond(body: dict[str, Any]) -> dict[str, Any]:
            if body.get("tools"):
                block = {"type": "tool_use", "id": "toolu_1", "name": tool, "input": arguments}
                return reply_body([block], "tool_use", MODEL)
            text = {"type": "text", "text": draft or "{}", "citations": None}
            return reply_body([text], "end_turn", MODEL)

        return claude_client(world.settings, ScriptedTransport(respond))

    return make


def test_the_scoring_version_is_4() -> None:
    assert SCORING_VERSION == 4


def test_the_apps_refusal_passes_u05(worlds: Worlds) -> None:
    u05 = item("U05")
    record, _ = run_item(u05, worlds.get(u05), routing_to("aggregate_metric", DECEMBER_2027))
    assert record["status"] == "passed", record["reasons"]
    assert record["app_refusal"] is True
    assert record["checks"] == {
        "app_refusal": True,
        "kind": True,
        "mentions:2027|range|available|covers|ends|after": True,
    }
    assert record["routed_tool"] == "aggregate_metric"
    assert record["telemetry"]["calls"] == 1


def test_a_zero_answer_to_u05_still_fails(worlds: Worlds) -> None:
    u05 = item("U05")
    world = worlds.get(u05)
    january = {**DECEMBER_2027, "date_range": {"start": "2026-11-01", "end": "2026-11-30"}}
    draft = json.dumps({"headline": "Sales total $0.00.", "details": ["None."], "caveats": []})
    record, _ = run_item(u05, world, routing_to("aggregate_metric", january, draft))
    assert record["status"] == "failed"
    assert record["app_refusal"] is False
    assert {"tool", "kind", "missing_fields"} <= set(record["reasons"])


def test_report_unsupported_still_passes_u05(worlds: Worlds) -> None:
    u05 = item("U05")
    decline = {
        "reason": "The data ends in November 2026, so December 2027 is not covered.",
        "missing_fields": ["December 2027"],
    }
    record, _ = run_item(u05, worlds.get(u05), routing_to("report_unsupported", decline))
    assert record["status"] == "passed" and record["app_refusal"] is False


def unsupported(reason: str, alternative: str = "", **extra: Any) -> dict[str, Any]:
    return {
        "kind": "unsupported",
        "result": None,
        "answer": None,
        "unsupported": {
            "reason": reason,
            "missing_fields": [],
            "suggested_alternative": alternative,
        },
        **extra,
    }


EN = "There is no data for Dec 1–31, 2027. The data covers Jun 1, 2025 to Nov 30, 2026."
FR = (
    "Il n'y a aucune donnée pour la période 1–31 déc. 2027. Les données couvrent du "
    "1 juin 2025 au 30 nov. 2026."
)


@pytest.mark.parametrize(("text", "locale"), [(EN, "en-CA"), (FR, "fr-CA")])
def test_app_refusal_accepts_the_covered_dates_in_each_locale(text: str, locale: str) -> None:
    assert app_refusal(unsupported(text), COVERAGE, locale)


@pytest.mark.parametrize(
    "response",
    [
        unsupported("There is no data for Dec 1–31, 2027."),  # no covered dates
        unsupported("The data covers Jun 1, 2025 to Oct 31, 2026."),  # wrong last date
        unsupported(EN + " Sales were $0.00."),  # an amount
        unsupported(EN + " Sales were 0."),  # a zero
        unsupported(EN + " Down 5%."),  # a percentage
        unsupported(EN, result={"tool_name": "aggregate_metric"}),  # a result is shown
        {**unsupported(EN), "kind": "answer"},
        None,
    ],
)
def test_app_refusal_rejects_numbers_or_missing_dates(response: dict[str, Any] | None) -> None:
    assert not app_refusal(response, COVERAGE, "en-CA")


def test_coverage_is_computed_with_plain_pandas() -> None:
    import pandas as pd

    frame = pd.DataFrame({"d": ["2025-06-01", None, "2026-11-30"], "e": [None, None, None]})
    assert date_coverage(frame, ["e", "d"]) == COVERAGE
    assert date_coverage(frame, ["e"]) is None


def test_explanation_drafts_keep_their_text_in_the_record(worlds: Worlds) -> None:
    s01 = item("S01")
    bad = json.dumps({"headline": "Sales were $1.00.", "details": ["x"], "caveats": []})
    record, _ = run_item(
        s01, worlds.get(s01), routing_to("aggregate_metric", dict(s01.expected_params or {}), bad)
    )
    assert [d["texts"] for d in record["drafts"]] == [["Sales were $1.00.", "x"]] * 2
    assert all(d["reason"].startswith("grounding") for d in record["drafts"])


# ----- re-scoring saved runs (scoring version 4) -----

V7_HAIKU = ROOT / "eval" / "results" / "20261216T071410Z_claude-haiku-5-5_medium.json"


def saved(item_id: str) -> dict[str, Any]:
    data = json.loads(V7_HAIKU.read_text(encoding="utf-8"))
    return next(r for r in data["records"] if r["id"] == item_id)


def test_rescoring_keeps_u05s_saved_zero_answer_failed(worlds: Worlds) -> None:
    u05 = item("U05")
    record = saved("U05")
    assert record["texts"][0].startswith("Sales for December 2027 total $0.00")
    out = rescore_record(u05, worlds.get(u05), record, answer_key())
    assert out["status"] == "failed"


def test_rescoring_an_answer_whose_saved_period_is_now_refused_does_not_crash(
    worlds: Worlds,
) -> None:
    # S01's saved record with U05's December 2027 parameters: the tool now refuses them.
    s01 = item("S01")
    record = {**saved("S01"), "parameters": DECEMBER_2027}
    out = rescore_record(s01, worlds.get(s01), record, answer_key())
    assert out["status"] == "failed"
    assert out["routing"]["numbers_ok"] is False
