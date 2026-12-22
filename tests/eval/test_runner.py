"""eval/run_eval.py without paid calls: the cost limit, API errors, resume, record and CLI.

The Anthropic API is a mock transport (scripted replies, or HTTP errors); the database and
Storage are the in-memory stand-ins. Nothing here reads the real key or contacts a network.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from app.ai.client import ClaudeClient
from eval import run_eval
from eval.items import Item, read_items, select
from eval.run_eval import RunOptions, RunState, load_resume, run
from eval.scripted import reply_body, responder
from eval.world import ScriptedTransport, World, claude_client, eval_settings
from tests.eval.synthetic import EFFORT, MODEL, CiClients, synthetic_run

# One answer item at these token counts costs 2 x (1000 x $4 + 200 x $20) / 1M = US$0.016.
TOKENS = (1000, 200)
PER_ANSWER = Decimal("0.016")


def _error_client(status: int | None, headers: dict[str, str] | None = None) -> Any:
    def handle(_request: httpx2.Request) -> httpx2.Response:
        if status is None:
            raise httpx2.ConnectError("network down")
        body = {"type": "error", "error": {"type": "error", "message": "no"}}
        return httpx2.Response(
            status,
            content=json.dumps(body).encode("utf-8"),
            headers={"content-type": "application/json", "retry-after-ms": "1", **(headers or {})},
        )

    def make(_item: Item, world: World) -> ClaudeClient:
        return claude_client(world.settings, httpx2.MockTransport(handle))

    return make


def _meta(ids: str) -> dict[str, Any]:
    return {
        "model": MODEL,
        "effort": EFFORT,
        "prompt_version": "v5",
        "questions_sha256": "q",
        "filter": ids,
        "scope": "subset",
        "started_at": "t",
        "complete": False,
        "synthetic": False,
        "stop_reason": None,
    }


def _run(path: Path, ids: str, client_for: Any, **kw: Any) -> RunState:
    items = select(read_items(), ids)
    settings = eval_settings(model=MODEL, effort=EFFORT)
    state = RunState(_meta(ids), earlier_cost=kw.pop("earlier", Decimal(0)))
    opts = RunOptions(settings, client_for, kw.pop("max_cost", Decimal(2)), {}, **kw)
    return run(items, state, path, opts)


# ----- the cost limit -----


def test_the_run_stops_before_a_question_that_could_pass_the_limit(tmp_path: Path) -> None:
    out = tmp_path / "run.json"
    state, _ = synthetic_run(out, ("S01", "S12", "S19"), max_cost=Decimal("0.04"), tokens=TOKENS)
    assert [r["id"] for r in state.records] == ["S01"]  # 0.016 + 2 x 0.016 > 0.04
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["meta"]["complete"] is False
    assert "--max-cost US$0.04" in data["meta"]["stop_reason"]
    assert out.with_suffix(".md").read_text(encoding="utf-8").count("NOT a full result") == 1


def test_the_high_estimate_also_bounds_the_next_question(tmp_path: Path) -> None:
    state, _ = synthetic_run(
        tmp_path / "r.json", ("S01",), max_cost=Decimal("0.5"), high={"S01": Decimal("0.6")}
    )
    assert state.records == [] and state.meta["complete"] is False


def test_results_are_saved_after_every_question(tmp_path: Path) -> None:
    out = tmp_path / "run.json"
    saved: list[int] = []

    def on_item(_record: dict[str, Any], _probe: Any) -> None:
        if out.exists():
            saved.append(len(json.loads(out.read_text(encoding="utf-8"))["records"]))

    _run(out, "S01,A01,U02", CiClients(), on_item=on_item)
    assert saved == [1, 2]  # the earlier questions are saved before the next one ends


# ----- API errors -----


@pytest.mark.parametrize(
    ("status", "kind"),
    [(429, "rate_limit"), (529, "overloaded"), (None, "network"), (503, "server")],
)
def test_a_transient_api_error_is_an_error_not_a_wrong_answer(
    tmp_path: Path, status: int | None, kind: str
) -> None:
    state = _run(tmp_path / "r.json", "A01,U02", _error_client(status))
    assert [r["status"] for r in state.records] == ["error", "error"]
    assert state.records[0]["reasons"][0] == kind
    assert state.meta["complete"] is False and "API errors" in state.meta["stop_reason"]
    summary = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["summary"]
    assert summary["groups"]["ambiguous"]["n"] == 0  # left out of every rate
    assert summary["groups"]["ambiguous"]["errors"] == 1


@pytest.mark.parametrize(
    ("status", "kind"), [(401, "auth"), (403, "auth"), (400, "invalid_request"), (402, "billing")]
)
def test_an_auth_billing_or_invalid_request_error_stops_the_run(
    tmp_path: Path, status: int, kind: str
) -> None:
    state = _run(tmp_path / "r.json", "A01,U02", _error_client(status))
    assert [r["id"] for r in state.records] == ["A01"]
    assert state.records[0]["fatal"] is True
    assert state.meta["stop_reason"] == f"fatal API error ({kind}) at A01"


# ----- resume -----


def test_resume_skips_finished_items_and_counts_the_earlier_cost(tmp_path: Path) -> None:
    first = tmp_path / "first.json"
    clients = CiClients(TOKENS)
    _run(first, "S01,S12,A01", clients, max_cost=Decimal("0.04"))
    meta = _meta("S01,S12,A01")
    done, earlier = load_resume(first, meta)
    assert set(done) == {"S01"} and earlier == PER_ANSWER
    again = CiClients(TOKENS)
    state = _run(
        tmp_path / "second.json",
        "S01,S12,A01",
        again,
        done=done,
        earlier=earlier,
        max_cost=Decimal("0.1"),
    )
    assert set(again.kinds) == {"S12", "A01"}  # S01 is never paid for twice
    assert [r["id"] for r in state.records] == ["S01", "S12", "A01"]
    assert state.meta["complete"] is True
    # A01 has one routing call: 1000 x $4 + 200 x $20 per million.
    assert Decimal(state.meta["total_cost_usd"]) == PER_ANSWER * 2 + PER_ANSWER / 2


@pytest.mark.parametrize("field", ["model", "effort", "prompt_version", "questions_sha256"])
def test_resume_refuses_a_different_configuration(tmp_path: Path, field: str) -> None:
    first = tmp_path / "first.json"
    _run(first, "A01", CiClients())
    meta = {**_meta("A01"), field: "other"}
    with pytest.raises(run_eval.UsageError, match=field):
        load_resume(first, meta)


def test_resume_refuses_a_synthetic_run(tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    synthetic_run(out, ("A01",))
    with pytest.raises(run_eval.UsageError, match="synthetic"):
        load_resume(out, _meta("A01"))


# ----- record -----


def test_record_writes_reply_bodies_without_headers_or_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_eval, "CASSETTES", tmp_path / "cassettes")
    writer = run_eval.cassette_writer(MODEL, EFFORT, "v5")
    _run(tmp_path / "r.json", "S01,A01", CiClients(), on_item=writer)
    files = sorted((tmp_path / "cassettes" / "v5" / f"{MODEL}-{EFFORT}").glob("*.json"))
    assert [f.stem for f in files] == ["A01", "S01"]
    text = files[1].read_text(encoding="utf-8")
    cassette = json.loads(text)
    assert len(cassette["replies"]) == 2 and cassette["replies"][0]["type"] == "message"
    assert "x-api-key" not in text and "eval-offline-not-a-key" not in text


# ----- the command line -----


def test_the_dry_run_counts_items_and_calls_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_eval.main([]) == 0
    out = capsys.readouterr().out
    assert "62 scored, 3 French variants (formatting), 1 skipped (phase 6)" in out
    assert "65 paid questions" in out
    assert "Owner's command: uv run python eval/run_eval.py --live --model claude-haiku-5-5" in out
    assert "WARNING" not in out  # a full Haiku run fits US$2.00
    assert run_eval.main(["--model", "claude-opus-5-5"]) == 0
    opus = capsys.readouterr().out
    assert "WARNING: this run could pass --max-cost US$2.00" in opus


def test_the_smoke_filter_covers_all_three_behaviours() -> None:
    smoke = select(read_items(), "smoke")
    assert [(i.id, i.expected_tool) for i in smoke] == [
        ("S01", "aggregate_metric"),
        ("A01", "ask_clarification"),
        ("U02", "report_unsupported"),
    ]


@pytest.mark.parametrize(
    "argv",
    [
        ["--model", MODEL, "--live"],
        ["--record"],
        ["--resume", "x.json"],
        ["--max-cost", "0"],
        ["--max-cost", "abc"],
        ["--filter", "Z99"],
    ],
)
def test_bad_options_are_refused(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert run_eval.main(argv) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_live_without_a_key_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoKey:
        anthropic_api_key = None

    monkeypatch.setattr(run_eval, "LiveKey", NoKey)
    assert run_eval.main(["--live", "--filter", "A01"]) == 2


def test_a_live_run_saves_its_result_and_stops_on_a_fatal_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live path with a fake key and an API that answers 401 (nothing leaves the test)."""

    class FakeKey:
        anthropic_api_key = SecretStr("test-not-a-key")

    def refusing_client(settings: Any) -> ClaudeClient:
        return _error_client(401)(None, type("W", (), {"settings": settings})())

    monkeypatch.setattr(run_eval, "LiveKey", FakeKey)
    monkeypatch.setattr(run_eval, "RESULTS", tmp_path)
    monkeypatch.setattr(run_eval, "claude_client", refusing_client)
    assert run_eval.main(["--live", "--filter", "smoke"]) == 1
    [result] = tmp_path.glob("*_subset.json")
    meta = json.loads(result.read_text(encoding="utf-8"))["meta"]
    assert meta["complete"] is False and meta["stop_reason"].startswith("fatal API error (auth)")
    assert meta["scope"] == "subset" and meta["synthetic"] is False


def test_a_rescued_regeneration_is_counted(tmp_path: Path) -> None:
    """The first draft invents a number; the regeneration is the good draft."""

    def make(item: Item, world: World) -> ClaudeClient:
        good = responder(item, world, MODEL)
        drafts: list[int] = []

        def respond(body: dict[str, Any]) -> dict[str, Any]:
            if body.get("tools"):
                return good(body)
            drafts.append(1)
            if len(drafts) == 1:
                bad = json.dumps({"headline": "Sales were $1.00.", "details": ["x"], "caveats": []})
                return reply_body([{"type": "text", "text": bad}], "end_turn", MODEL)
            return good(body)

        return claude_client(world.settings, ScriptedTransport(respond))

    _run(tmp_path / "r.json", "S01", make)
    data = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    [record] = data["records"]
    assert record["explanation"]["failures"] == ["grounding:number"]
    assert record["source"] == "ai" and record["drafts"][0]["app_grounded"] is False
    assert data["summary"]["rescued"] == {"passed": 1, "n": 1, "rate": 1.0}
    assert data["summary"]["first_draft_grounding_app"] == {"passed": 0, "n": 1, "rate": 0.0}


# ----- code review fixes -----


def test_an_unknown_cost_stops_the_run(tmp_path: Path) -> None:
    """A model without a price (for example a fallback) cannot be held to --max-cost."""

    def make(item: Item, world: World) -> ClaudeClient:
        scripted = responder(item, world, "claude-unpriced-model", (10, 10))
        return claude_client(world.settings, ScriptedTransport(scripted))

    state = _run(tmp_path / "r.json", "A01,U02", make)
    assert [r["id"] for r in state.records] == ["A01"]
    assert state.records[0]["telemetry"]["cost_usd"] is None
    assert state.meta["complete"] is False and "unknown cost at A01" in state.meta["stop_reason"]


def test_the_suggested_limit_lets_a_run_at_its_high_estimates_finish(tmp_path: Path) -> None:
    items = select(read_items(), "S01,S12,S19")
    high = {i.id: PER_ANSWER for i in items}
    from eval.costs import Estimate

    est = Estimate(MODEL, EFFORT, 3, 0, 0, PER_ANSWER * 3, PER_ANSWER * 3, high, "test")
    state = _run(
        tmp_path / "r.json", "S01,S12,S19", CiClients(TOKENS), max_cost=est.suggested_max_cost()
    )
    assert state.meta["complete"] is True


def test_record_skips_items_that_did_not_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_eval, "CASSETTES", tmp_path / "cassettes")
    writer = run_eval.cassette_writer(MODEL, EFFORT, "v5")

    def wrong(item: Item, world: World) -> ClaudeClient:  # routes S01 to the wrong tool
        other = next(i for i in read_items() if i.id == "S08")
        return claude_client(world.settings, ScriptedTransport(responder(other, world, MODEL)))

    state = _run(tmp_path / "r.json", "S01", wrong, on_item=writer)
    assert state.records[0]["status"] == "failed"
    assert not (tmp_path / "cassettes").exists()


def test_an_unpriced_model_is_refused_without_a_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run_eval.main(["--model", "claude-unknown"]) == 2
    err = capsys.readouterr().err
    assert "no price for claude-unknown" in err and "Traceback" not in err


def test_saves_leave_no_temporary_file(tmp_path: Path) -> None:
    _run(tmp_path / "r.json", "A01", CiClients())
    assert sorted(p.name for p in tmp_path.iterdir()) == ["r.json", "r.md"]


def test_a_follow_up_whose_first_turn_failed_is_an_error_and_not_paid(tmp_path: Path) -> None:
    items = select(read_items(), "F02")
    settings = eval_settings(model=MODEL, effort=EFFORT)
    asked: list[str] = []

    def client_for(item: Item, world: World) -> ClaudeClient:
        asked.append(item.id)
        return CiClients()(item, world)

    def failing_first_turn(item: Item, world: World) -> ClaudeClient:
        return _error_client(401)(item, world)

    state = RunState(_meta("F02"))
    opts = RunOptions(settings, client_for, Decimal(2), {})
    original = run_eval.scripted_first_turn
    run_eval.scripted_first_turn = lambda _model: failing_first_turn  # type: ignore[assignment]
    try:
        run(items, state, tmp_path / "r.json", opts)
    finally:
        run_eval.scripted_first_turn = original
    [record] = state.records
    assert record["status"] == "error" and record["reasons"][0].startswith("first_turn")
    assert asked == []  # the follow-up was never asked


# ----- security review fixes -----


def test_the_dry_run_never_reads_the_key_or_builds_a_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the dry run must not read the key or build a client")

    monkeypatch.setattr(run_eval, "LiveKey", refuse)
    monkeypatch.setattr(run_eval, "claude_client", refuse)
    assert run_eval.main(["--filter", "smoke"]) == 0


@pytest.mark.parametrize("bad", ["-50", "NaN", "Infinity", "abc"])
def test_resume_refuses_invalid_costs(tmp_path: Path, bad: str) -> None:
    first = tmp_path / "first.json"
    _run(first, "A01", CiClients(TOKENS))
    data = json.loads(first.read_text(encoding="utf-8"))
    data["records"][0]["telemetry"]["cost_usd"] = bad
    first.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(run_eval.UsageError, match="invalid cost"):
        load_resume(first, _meta("A01"))
    data["records"][0]["telemetry"]["cost_usd"] = "0.01"
    data["meta"]["earlier_cost_usd"] = bad
    first.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(run_eval.UsageError, match="invalid cost"):
        load_resume(first, _meta("A01"))


def test_resume_refuses_malformed_records(tmp_path: Path) -> None:
    first = tmp_path / "first.json"
    _run(first, "A01", CiClients())
    data = json.loads(first.read_text(encoding="utf-8"))
    data["records"][0]["status"] = "wonderful"
    first.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(run_eval.UsageError, match="malformed"):
        load_resume(first, _meta("A01"))


def test_invalid_settings_never_print_the_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sentinel = "sk-ant-sentinel-must-not-appear"

    class Key:
        anthropic_api_key = SecretStr(sentinel)

    monkeypatch.setattr(run_eval, "LiveKey", Key)
    monkeypatch.setenv("QUESTION_DEADLINE_S", "200")  # longer than QUESTION_WAIT_S: invalid
    assert run_eval.main(["--live", "--filter", "smoke"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("Invalid settings:") and sentinel not in err


def test_an_unexpected_exception_keeps_the_items_cost_and_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import eval.evaluate as evaluate_module

    def broken_score(*_args: Any, **_kwargs: Any) -> Any:
        raise KeyError("a scoring bug")

    monkeypatch.setattr(evaluate_module, "score", broken_score)
    state = _run(tmp_path / "r.json", "S01,A01", CiClients(TOKENS))
    [record] = state.records
    assert record["status"] == "error" and record["reasons"] == ["unexpected KeyError"]
    assert Decimal(record["telemetry"]["cost_usd"]) == PER_ANSWER  # the paid calls are kept
    assert state.meta["stop_reason"] == "error (unexpected KeyError) at S01"
    saved = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert Decimal(saved["meta"]["total_cost_usd"]) == PER_ANSWER


def test_two_runs_in_the_same_second_get_separate_files(tmp_path: Path) -> None:
    meta = _meta("A01")
    first = run_eval.result_path(meta, tmp_path)
    second = run_eval.result_path(meta, tmp_path)
    assert first != second and first.exists() and second.exists()
