"""Prompt text and tool schemas cannot change without a new PROMPT_VERSION (app/ai/CLAUDE.md)."""

from __future__ import annotations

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
        "(app/config.py and .env.example), run `uv run python -m app.ai.prompt_version "
        "--write`, and re-run the affected evaluation items with /run-eval."
    )


def test_the_env_example_names_the_same_version() -> None:
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    version = Settings.model_fields["prompt_version"].default
    assert f"PROMPT_VERSION={version}\n" in example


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
