"""The container's start command and build context (step 8.1).

The image itself is built and run in CI by scripts/container_smoke.py (job "container (docker
smoke)"); these fast checks read the Dockerfile and .dockerignore on every OS.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from app.config import GRACEFUL_SHUTDOWN_S

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"


def _instructions() -> list[tuple[str, str]]:
    """(INSTRUCTION, arguments) with line continuations joined and comments dropped."""
    text = DOCKERFILE.read_text(encoding="utf-8").replace("\r\n", "\n")
    text = re.sub(r"\\\n", " ", text)
    result = []
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            keyword, _, rest = stripped.partition(" ")
            result.append((keyword.upper(), rest.strip()))
    return result


def _start_command() -> list[str]:
    cmds = [rest for keyword, rest in _instructions() if keyword == "CMD"]
    assert len(cmds) == 1, "exactly one CMD"
    form = json.loads(cmds[0])  # exec form: a JSON array
    assert form[:2] == ["sh", "-c"], "sh -c only to expand $PORT"
    words = shlex.split(form[2])
    assert words[:2] == ["exec", "uvicorn"], "exec: uvicorn is PID 1 and receives SIGTERM"
    return words[1:]


def _option(words: list[str], name: str) -> list[str]:
    return [words[i + 1] for i, word in enumerate(words) if word == name]


def test_graceful_shutdown_matches_config() -> None:
    assert _option(_start_command(), "--timeout-graceful-shutdown") == [str(GRACEFUL_SHUTDOWN_S)]


def test_one_worker_on_port_from_environment() -> None:
    words = _start_command()
    assert words[1] == "app.main:app"
    assert _option(words, "--workers") == ["1"]
    assert _option(words, "--host") == ["0.0.0.0"]  # noqa: S104 - the container's own interface
    assert _option(words, "--port") == ["${PORT:-8080}"]


def test_base_images_pinned_no_build_args_non_root() -> None:
    instructions = _instructions()
    froms = [rest.split()[0] for keyword, rest in instructions if keyword == "FROM"]
    assert froms
    assert all(re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", image) for image in froms)
    pythons = [image for image in froms if image.startswith("python:")]
    assert pythons and all(image.startswith("python:3.12.") for image in pythons)
    assert not [rest for keyword, rest in instructions if keyword == "ARG"]
    users = [rest for keyword, rest in instructions if keyword == "USER"]
    assert users and users[-1].split(":")[0] not in ("", "0", "root")


def _ignore_patterns() -> list[tuple[bool, re.Pattern[str]]]:
    """(negated, regex) per .dockerignore line, following Docker's matching rules."""
    patterns = []
    for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        negated = raw.startswith("!")
        raw = raw.removeprefix("!").strip("/")
        regex = ""
        i = 0
        while i < len(raw):
            if raw.startswith("**/", i):
                regex, i = regex + "(?:.*/)?", i + 3
            elif raw.startswith("**", i):
                regex, i = regex + ".*", i + 2
            elif raw[i] == "*":
                regex, i = regex + "[^/]*", i + 1
            elif raw[i] == "?":
                regex, i = regex + "[^/]", i + 1
            elif raw[i] == "[":
                end = raw.index("]", i)
                regex, i = regex + raw[i : end + 1], end + 1
            else:
                regex, i = regex + re.escape(raw[i]), i + 1
        patterns.append((negated, re.compile(regex)))
    return patterns


def _sent_to_docker(path: str) -> bool:
    """Docker excludes a path if the last pattern matching it or a parent folder is not negated."""
    parents = ["/".join(path.split("/")[: n + 1]) for n in range(path.count("/") + 1)]
    excluded = False
    for negated, pattern in _ignore_patterns():
        if any(pattern.fullmatch(part) for part in parents):
            excluded = not negated
    return not excluded


@pytest.mark.parametrize(
    "path",
    [
        "app/main.py",
        "app/config.py",
        "app/ai/prompts/routing_system.md",
        "app/ai/prompts/explanation_system.md",
        "app/ai/prompt_versions.json",
        "pyproject.toml",
        "uv.lock",
    ],
)
def test_build_context_includes(path: str) -> None:
    assert _sent_to_docker(path)


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.example",
        ".env.local",
        "app/.env",
        "app/ai/.env.dev",
        # Allowed by a file-type rule, so only the **/.env* line keeps them out.
        "app/.env.py",
        "app/ai/prompts/.env.md",
        ".git/config",
        ".claude/settings.json",
        ".mcp.json",
        "CLAUDE.md",
        "app/ai/CLAUDE.md",
        "app/analytics/CLAUDE.md",
        "docs/PRD.md",
        "eval/run_eval.py",
        "tests/test_container.py",
        "db/migrations/001_initial.sql",
        "e2e/package.json",
        "sample-data/demo_retail_clean.csv",
        "scripts/container_smoke.py",
        "app/__pycache__/main.cpython-312.pyc",
        "app/ai/module.pyc",
        "Dockerfile",
        "coverage.json",
        # Stray local files under app/ (security review step 8.1, M1).
        "app/storage/test-key.pem",
        "app/db/dev.sqlite",
        "app/ai/notes.txt",
        "app/ai/prompts/draft.txt",
        "app/.DS_Store",
        "app/settings.json",
    ],
)
def test_build_context_excludes(path: str) -> None:
    assert not _sent_to_docker(path)


def _tracked_app_files() -> list[str]:
    git = shutil.which("git")
    assert git, "git is needed to list the tracked files"
    listing = subprocess.run(  # noqa: S603 - fixed arguments, git from PATH
        [git, "ls-files", "-z", "app"], cwd=ROOT, capture_output=True, check=True
    )
    return [name for name in listing.stdout.decode("utf-8").split("\0") if name]


def test_every_tracked_runtime_file_in_app_is_sent() -> None:
    """The allowlist names file types: a new kind of runtime file under app/ must be added."""
    files = [name for name in _tracked_app_files() if not name.endswith("/CLAUDE.md")]
    assert any(name.startswith("app/ai/prompts/") for name in files)
    assert [name for name in files if not _sent_to_docker(name)] == []
