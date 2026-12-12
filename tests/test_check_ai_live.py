"""eval/check_ai_live.py: refuses to run without --live first (before loading the SDK); finds
the first strictness level the API accepts; prints API errors as one line."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx2
import pytest

from app.errors import LlmUnavailableError
from tests.ai.fakes import FakeApi, json_response, message, text

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "eval" / "check_ai_live.py"

# Runs the script's main() and reports whether the Anthropic SDK or app code was imported.
PROBE = "\n".join(
    [
        "import runpy, sys",
        "try:",
        "    runpy.run_path({script!r}, run_name='__main__')",
        "except SystemExit as exc:",
        "    code = exc.code",
        "print('anthropic' in sys.modules, any(m.startswith('app') for m in sys.modules), code)",
    ]
)


@pytest.mark.parametrize("args", [[], ["--dry-run"], ["-v", "--live"], ["live"]])
def test_it_refuses_without_live_as_the_first_argument(args: list[str]) -> None:
    probe = PROBE.format(script=str(SCRIPT))
    done = subprocess.run(  # noqa: S603 - a fixed interpreter and script
        [sys.executable, "-c", probe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        timeout=60,
        check=False,
    )
    assert done.stdout.strip() == "False False 2", done.stderr
    assert "Refusing to run" in done.stderr
    assert "--live" in done.stderr


def test_an_unknown_option_after_live_is_refused_before_loading_the_sdk() -> None:
    probe = PROBE.format(script=str(SCRIPT))
    done = subprocess.run(  # noqa: S603 - a fixed interpreter and script
        [sys.executable, "-c", probe, "--live", "--level=B"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        timeout=60,
        check=False,
    )
    assert done.stdout.strip() == "False False 2", done.stderr
    assert "--find-level" in done.stderr


# ----- --find-level, against a fake API at the network edge (no real calls) -----

GRAMMAR_400 = (
    "The compiled grammar is too large, which would cause performance issues. Simplify your "
    "tool schemas or reduce the number of strict tools."
)


def _script() -> Any:
    spec = importlib.util.spec_from_file_location("check_ai_live_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _refusal(status: int, text: str) -> httpx2.Response:
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": text}}
    return httpx2.Response(
        status,
        content=json.dumps(body).encode("utf-8"),
        headers={"content-type": "application/json"},
    )


def _accepted() -> httpx2.Response:
    return json_response(message([text("ready")], stop_reason="max_tokens"))


def _client(api: FakeApi) -> Any:
    return api.client(anthropic_max_retries=0)


def test_find_level_moves_on_only_after_grammar_refusals(
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = _script()
    api = FakeApi([_refusal(400, GRAMMAR_400), _refusal(400, "Schema is too complex"), _accepted()])
    found = script.find_level(_client(api), "SYSTEM")
    assert found is not None and found[0] == "C"
    assert found[1].input_tokens == 1000
    strict = [sum(bool(t.get("strict")) for t in r["tools"]) for r in api.requests]
    assert strict == [12, 7, 5]
    assert {r["max_tokens"] for r in api.requests} == {script.PROBE_MAX_TOKENS}
    out = capsys.readouterr().out
    assert f"refused. API error 400 (BadRequestError): {GRAMMAR_400}" in out
    assert "Level C (5 strict tools, grammar_size" in out and "accepted." in out
    assert "Probe at level C" in out and "est. cost US$" in out
    assert "Traceback" not in out


@pytest.mark.parametrize(
    "response",
    [
        _refusal(400, "max_tokens: must be at least 1"),  # a 400 about something else
        _refusal(401, "invalid x-api-key"),
        _refusal(413, "The compiled grammar is too large"),  # not a 400
    ],
)
def test_find_level_stops_at_any_other_error(response: httpx2.Response) -> None:
    script = _script()
    api = FakeApi([response, _accepted()])
    with pytest.raises(LlmUnavailableError):
        script.find_level(_client(api), "SYSTEM")
    assert len(api.requests) == 1


def test_find_level_reports_none_when_no_level_is_accepted() -> None:
    script = _script()
    api = FakeApi([_refusal(400, GRAMMAR_400) for _ in range(4)])
    assert script.find_level(_client(api), "SYSTEM") is None
    assert [sum(bool(t.get("strict")) for t in r["tools"]) for r in api.requests] == [12, 7, 5, 0]


def test_an_api_error_is_one_line_with_status_and_message_and_no_key() -> None:
    script = _script()
    api = FakeApi([_refusal(400, "bad\nrequest for key sk-ant-api03-abc_DEF-123 here")])
    with pytest.raises(LlmUnavailableError) as caught:
        _client(api).create(system="S", messages=[{"role": "user", "content": "x"}])
    line = script.error_line(caught.value)
    assert line == "API error 400 (BadRequestError): bad request for key [key] here"
    assert not script.is_grammar_refusal(caught.value)


def test_a_connection_failure_has_no_status() -> None:
    script = _script()
    api = FakeApi([httpx2.ConnectError("refused")])
    with pytest.raises(LlmUnavailableError) as caught:
        _client(api).create(system="S", messages=[{"role": "user", "content": "x"}])
    assert script.error_line(caught.value).startswith("API error - (APIConnectionError): ")


def test_terminal_escapes_in_an_api_message_are_removed() -> None:
    script = _script()
    api = FakeApi([_refusal(400, "bad \u001b[2K\u009b31m\u202eforged\u0007 line")])
    with pytest.raises(LlmUnavailableError) as caught:
        _client(api).create(system="S", messages=[{"role": "user", "content": "x"}])
    line = script.error_line(caught.value)
    assert line == "API error 400 (BadRequestError): bad [2K31mforged line"
    for hidden in ("\u001b", "\u009b", "\u202e", "\u0007"):
        assert hidden not in line


def test_a_refused_tool_call_prints_one_line_and_exits_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from app.ai.tools import parse_tool_call

    script = _script()
    bad = {"metric": "sales", "agg": "sum", "filters": [{"column": "c\u001b", "op": "eq"}]}
    assert script.guarded(lambda: parse_tool_call("aggregate_metric", bad, {})[0] and 0) == 1
    out = capsys.readouterr().out
    assert out == "Tool call refused: Invalid parameters: filters.0.values is missing.\n"


def test_an_api_error_inside_the_run_prints_one_line_and_exits_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = _script()
    api = FakeApi([_refusal(401, "invalid x-api-key")])
    client = _client(api)
    code = script.guarded(
        lambda: client.create(system="S", messages=[{"role": "user", "content": "x"}]) and 0
    )
    assert code == 1
    assert capsys.readouterr().out == "API error 401 (AuthenticationError): invalid x-api-key\n"
