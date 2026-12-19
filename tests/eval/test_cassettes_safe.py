"""Recorded cassettes hold reply bodies only: never a key, an auth header or a token (TD-065).

Every committed file under tests/cassettes/ is scanned with the same patterns the recorder
uses before it writes (eval/run_eval.py, cassette_secrets); the test passes on an empty or
missing folder and fails on a planted fake key.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from eval import run_eval
from eval.run_eval import CASSETTES, cassette_secrets, cassette_writer

FAKE_KEY = "sk-ant-api03-" + "x" * 40  # shaped like a key, never a real one


def test_no_committed_cassette_holds_a_secret() -> None:
    files = sorted(CASSETTES.rglob("*.json")) if CASSETTES.exists() else []
    found = {
        f.relative_to(CASSETTES).as_posix(): names
        for f in files
        if (names := cassette_secrets(f.read_text(encoding="utf-8")))
    }
    assert found == {}


@pytest.mark.parametrize(
    ("planted", "name"),
    [
        (FAKE_KEY, "Anthropic key"),
        ('"x-api-key": "abc"', "x-api-key header"),
        ('"Authorization": "abc"', "authorization header"),
        ("authorization: abc", "authorization header"),
        ("Bearer eyJhbGciOiJSUzI1NiJ9abcdef", "bearer token"),
    ],
)
def test_a_planted_secret_is_found(planted: str, name: str) -> None:
    assert name in cassette_secrets(json.dumps({"replies": [{"text": planted}]}))


def test_the_key_in_use_is_found_whatever_its_shape() -> None:
    assert cassette_secrets("reply with key-abcdef123456", keys=["key-abcdef123456"]) == [
        "a configured secret"
    ]
    assert cassette_secrets("a short", keys=["short"]) == []  # too short to look for


@pytest.mark.parametrize(
    "text",
    [
        "The authorization of refunds is not in this dataset.",
        "Sales were bearer of good news.",
        '{"type": "message", "usage": {"input_tokens": 12}}',
    ],
)
def test_ordinary_reply_text_is_not_a_secret(text: str) -> None:
    assert cassette_secrets(text) == []


def test_a_cassette_holding_a_secret_is_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(run_eval, "CASSETTES", tmp_path / "cassettes")
    write = cassette_writer("m", "medium", "v8", keys=["live-key-123456789"])
    call = SimpleNamespace(message={"type": "message", "text": "echo live-key-123456789"})
    write({"id": "S01", "status": "passed"}, SimpleNamespace(calls=[call]))
    assert not (tmp_path / "cassettes").exists()
    out = capsys.readouterr().out
    assert "Not recorded S01" in out and "a configured secret" in out
    assert "live-key-123456789" not in out


def test_a_clean_cassette_is_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_eval, "CASSETTES", tmp_path / "cassettes")
    write = cassette_writer("m", "medium", "v8", keys=["live-key-123456789"])
    call = SimpleNamespace(message={"type": "message", "text": "Total sales were $10.00."})
    write({"id": "S01", "status": "passed"}, SimpleNamespace(calls=[call]))
    assert (tmp_path / "cassettes" / "v8" / "m-medium" / "S01.json").exists()


@pytest.mark.parametrize(
    ("planted", "name"),
    [
        # Built at run time: a token-shaped literal in the source trips the CI secret scan.
        (".".join(["eyJ" + "a" * 12, "b" * 12, "c" * 12]), "JWT"),
        ("sb_" + "secret_" + "x" * 12, "Supabase secret key"),
    ],
)
def test_supabase_tokens_and_keys_are_found(planted: str, name: str) -> None:
    assert name in cassette_secrets(json.dumps({"replies": [{"text": planted}]}))


def test_a_json_escaped_configured_secret_is_found() -> None:
    secret = r'pa"ss\word-123456'  # a quote and a backslash: escaped in the JSON text
    assert cassette_secrets(json.dumps({"text": secret}), keys=[secret]) == ["a configured secret"]


def test_every_configured_secret_is_passed_to_the_recorder() -> None:
    from tests.conftest import make_settings

    settings = make_settings()
    secrets = run_eval.configured_secrets(settings)
    assert settings.anthropic_api_key.get_secret_value() in secrets
    assert len(secrets) >= 2  # the Supabase secret key too
