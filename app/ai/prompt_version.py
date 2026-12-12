"""Hashes of the prompt text and tool schemas, recorded per PROMPT_VERSION.

app/ai/prompt_versions.json maps each version to the SHA-256 of
- the prompt files (app/ai/prompts/*.md, by name, UTF-8 with LF line endings), and
- the generated schemas (the 12 tool definitions and the explanation output schema, as JSON
  with sorted keys),
so Windows and Linux compute the same hashes. tests/test_prompt_version.py fails if either
changes without a new version (app/ai/CLAUDE.md): any wording or schema change is a prompt
change.

To record a new version: set the PROMPT_VERSION default in app/config.py (the source of
truth; .env.example leaves it unset), then run
    uv run python -m app.ai.prompt_version --write
and re-run the affected evaluation items with /run-eval.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from app.ai.context import PROMPTS, load_prompt
from app.ai.tools import tool_definitions
from app.presentation.answer import draft_schema

VERSIONS_FILE = Path(__file__).resolve().parent / "prompt_versions.json"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prompt_hash() -> str:
    parts = [f"## {path.name}\n{load_prompt(path.name)}" for path in sorted(PROMPTS.glob("*.md"))]
    return _sha256("\n".join(parts))


def schema_hash() -> str:
    schemas = {"tools": tool_definitions(), "explanation_output": draft_schema()}
    return _sha256(json.dumps(schemas, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def current_hashes() -> dict[str, str]:
    return {"prompts": prompt_hash(), "schemas": schema_hash()}


def recorded() -> dict[str, Any]:
    if not VERSIONS_FILE.exists():
        return {}
    data: dict[str, Any] = json.loads(VERSIONS_FILE.read_text(encoding="utf-8"))
    return data


def write(version: str) -> None:
    data = recorded()
    data[version] = current_hashes()
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    VERSIONS_FILE.write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    from app.config import Settings

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="record the current hashes")
    args = parser.parse_args()
    version = Settings.model_fields["prompt_version"].default
    if args.write:
        if version in recorded() and recorded()[version] != current_hashes():
            sys.stderr.write(f"{version} is already recorded with other hashes: bump it first\n")
            return 1
        write(version)
    sys.stdout.write(json.dumps({version: current_hashes()}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
