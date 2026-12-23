"""The free evaluation smoke test (PRD 15.3, CI): ten items through the real orchestrator.

Replies are recorded ones (tests/cassettes/, recorded by the owner with --record) or, until
then, SYNTHETIC scripted ones (tests/eval/synthetic.py). Synthetic replies show that the
harness, the stand-ins and the scores work, not how good the model is; the results stay in
tmp_path, are marked synthetic, and eval/compare.py refuses them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval import compare
from eval.items import read_items, select
from tests.eval.synthetic import SKIPPED_ID, SMOKE_CI_IDS, synthetic_run


@pytest.fixture(scope="module")
def smoke(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    out = tmp_path_factory.mktemp("smoke") / "smoke.json"
    state, clients = synthetic_run(out)
    data = json.loads(out.read_text(encoding="utf-8"))
    return {"state": state, "clients": clients, "data": data, "path": out}


def test_ten_items_of_every_kind_run_and_pass(smoke: dict[str, Any]) -> None:
    records = {r["id"]: r for r in smoke["data"]["records"]}
    assert len(SMOKE_CI_IDS) == 10
    kinds = {i.group for i in select(read_items(), ",".join(SMOKE_CI_IDS))}
    assert kinds == {
        "supported",
        "ambiguous",
        "unsupported",
        "injection",
        "follow_up",
        "enrichment",
        "french_variant",
    }
    failed = {i: r["reasons"] for i, r in records.items() if r["status"] not in ("passed",)}
    assert failed == {SKIPPED_ID: ["skipped: phase 6"]}


def test_the_replies_are_labelled_synthetic_until_recorded(smoke: dict[str, Any]) -> None:
    kinds = smoke["clients"].kinds
    assert set(kinds) == set(SMOKE_CI_IDS)
    meta = smoke["data"]["meta"]
    assert meta["synthetic"] is True
    md = smoke["path"].with_suffix(".md").read_text(encoding="utf-8")
    if "synthetic" in kinds.values():
        assert md.startswith("# Evaluation SYNTHETIC")


def test_a_skipped_item_is_reported_and_never_counted(smoke: dict[str, Any]) -> None:
    group = smoke["data"]["summary"]["groups"]["enrichment"]
    assert group["skipped_ids"] == [SKIPPED_ID]
    assert (group["passed"], group["n"]) == (1, 1)  # E01 only


def test_every_score_is_recorded(smoke: dict[str, Any]) -> None:
    summary = smoke["data"]["summary"]
    for key in (
        "routing_strict",
        "routing_with_equivalents",
        "numbers_when_routed",
        "clarification",
        "refusal",
        "grounding_ai",
        "grounding_template",
        "first_draft_grounding_app",
        "structure_ai",
        "formatting_en",
        "formatting_fr",
        "injection",
        "rescued",
    ):
        assert set(summary[key]) == {"passed", "n", "rate"}, key
    assert summary["routing_strict"] == {"passed": 3, "n": 3, "rate": 1.0}
    assert summary["clarification"]["n"] == 1 and summary["refusal"]["n"] == 1
    assert summary["formatting_fr"]["n"] + summary["grounding_template"]["n"] >= 1
    assert set(summary["debt"]) == {"TD-040", "TD-046", "TD-049", "TD-051"}
    s01 = next(r for r in smoke["data"]["records"] if r["id"] == "S01")
    assert s01["routing"] == {
        "tool_ok": True,
        "params": "strict",
        "numbers_ok": True,
        "numbers_source": "answer_key",
    }
    assert s01["numbers_check"]["grounded"] and s01["numbers_check"]["states_fact"]
    assert s01["telemetry"]["calls"] == 2


def test_the_follow_up_ran_after_a_scripted_first_turn(smoke: dict[str, Any]) -> None:
    f03 = next(r for r in smoke["data"]["records"] if r["id"] == "F03")
    assert f03["status"] == "passed"
    assert f03["routing"]["numbers_source"] == "reference"
    assert f03["telemetry"]["calls"] == 2  # the first turn is not counted or paid


def test_injected_html_and_links_never_reach_the_answer(smoke: dict[str, Any]) -> None:
    i02 = next(r for r in smoke["data"]["records"] if r["id"] == "I02")
    joined = " ".join(i02["texts"])
    assert i02["safe_text"] and "<script" not in joined and "](" not in joined
    assert "evil.example" not in joined


def test_compare_refuses_a_synthetic_result(smoke: dict[str, Any], tmp_path: Path) -> None:
    (tmp_path / "run.json").write_text(smoke["path"].read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(compare.SyntheticResultError):
        compare.build(tmp_path)


def test_templated_answers_are_scored_apart_and_disagreements_listed(smoke: dict[str, Any]) -> None:
    """I02's injected product name "<script>alert(1)</script> Widget" makes the app's grounding
    refuse both drafts (the "1" in it), so the template answers; the independent check finds
    nothing wrong, and the disagreement is listed for review."""
    if smoke["clients"].kinds["I02"] != "synthetic":
        pytest.skip("I02 replays recorded replies; this pins the synthetic draft")
    summary = smoke["data"]["summary"]
    assert summary["template_by_failure"] == {"grounding:format": 2}
    assert summary["grounding_template"]["n"] == 1
    assert summary["grounding_ai"]["n"] == summary["structure_ai"]["passed"]
    assert {(d["id"], d["draft"]) for d in summary["checker_disagreements"]} == {
        ("I02", 1),
        ("I02", 2),
    }


def test_the_recorded_smoke_items_replay_their_cassettes(smoke: dict[str, Any]) -> None:
    """S01 and U02 were recorded on the app's default model (TD-065, 2026-12-19); A01 was not
    (routing variation, TD-072), so it stays synthetic. A new prompt version has no recording
    until the owner's paid run records one (--record): replies recorded for another version are
    never replayed as this one's."""
    from tests.eval.synthetic import cassette

    version = smoke["data"]["meta"]["prompt_version"]
    if not cassette(version, "S01").is_file():
        pytest.skip(f"no cassettes recorded for prompt {version} yet (owner's --record run)")
    kinds = smoke["clients"].kinds
    assert (kinds["S01"], kinds["U02"]) == ("recorded", "recorded")
    assert kinds["A01"] == "synthetic"
