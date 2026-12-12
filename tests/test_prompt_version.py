"""Prompt text and tool schemas cannot change without a new PROMPT_VERSION (app/ai/CLAUDE.md)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.ai.prompt_version import VERSIONS_FILE, current_hashes, recorded
from app.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def test_the_current_prompts_and_schemas_match_the_recorded_version() -> None:
    version = Settings.model_fields["prompt_version"].default
    versions = recorded()
    assert version in versions, f"{version} is not in {VERSIONS_FILE.name}"
    assert versions[version] == current_hashes(), (
        f"Prompt text or tool schemas changed under {version}. Bump PROMPT_VERSION "
        "(app/config.py), run `uv run python -m app.ai.prompt_version "
        "--write`, and re-run the affected evaluation items with /run-eval."
    )


def test_the_env_example_leaves_the_version_to_the_code_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    example = ROOT / ".env.example"
    lines = example.read_text(encoding="utf-8").splitlines()
    assert not [line for line in lines if line.strip().startswith("PROMPT_VERSION")]
    assert "# PROMPT_VERSION=" in lines
    monkeypatch.delenv("PROMPT_VERSION", raising=False)
    settings = Settings(_env_file=example)  # type: ignore[call-arg]
    assert settings.prompt_version == Settings.model_fields["prompt_version"].default


def test_the_versions_file_is_lf_sorted_and_ends_with_a_newline() -> None:
    raw = VERSIONS_FILE.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    assert list(recorded()) == sorted(recorded())


def test_hashes_ignore_line_endings_of_the_prompt_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Windows checkout with CRLF prompt files gives the same hashes as Linux."""
    from app.ai import context, prompt_version

    before = current_hashes()
    for path in sorted(context.PROMPTS.glob("*.md")):
        crlf = path.read_text(encoding="utf-8").replace("\n", "\r\n")
        (tmp_path / path.name).write_bytes(crlf.encode("utf-8"))
    monkeypatch.setattr(context, "PROMPTS", tmp_path)
    monkeypatch.setattr(prompt_version, "PROMPTS", tmp_path)
    assert b"\r\n" in next(tmp_path.glob("*.md")).read_bytes()
    assert current_hashes() == before


def test_write_records_a_new_version_and_refuses_to_overwrite_a_changed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.ai import prompt_version

    target = tmp_path / "prompt_versions.json"
    monkeypatch.setattr(prompt_version, "VERSIONS_FILE", target)
    monkeypatch.setattr("sys.argv", ["prompt_version", "--write"])
    assert prompt_version.main() == 0
    version = Settings.model_fields["prompt_version"].default
    assert prompt_version.recorded() == {version: current_hashes()}
    assert target.read_bytes().endswith(b"}\n")
    # Same hashes again: fine. Different recorded hashes: refused, file unchanged.
    assert prompt_version.main() == 0
    stale = {version: {"prompts": "old", "schemas": "old"}}
    target.write_text(json.dumps(stale) + "\n", encoding="utf-8")
    assert prompt_version.main() == 1
    assert "bump it first" in capsys.readouterr().err
    assert prompt_version.recorded()[version]["prompts"] == "old"


def test_without_write_it_only_prints_the_hashes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.ai import prompt_version

    monkeypatch.setattr("sys.argv", ["prompt_version"])
    before = VERSIONS_FILE.read_bytes()
    assert prompt_version.main() == 0
    assert current_hashes()["prompts"] in capsys.readouterr().out
    assert VERSIONS_FILE.read_bytes() == before
