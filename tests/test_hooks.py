"""The workspace guard rails: paid API runs always ask; secrets are blocked in every shell.

Security review of step 5.1a, M3 and M5 (TD-044). The hooks run as Claude Code runs them:
a JSON tool call on stdin, the decision on stdout (ask) or exit code 2 (block).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / ".claude" / "hooks"


def run_hook(name: str, tool: str, command: str) -> subprocess.CompletedProcess[str]:
    payload = json.dumps({"tool_name": tool, "tool_input": {"command": command}})
    return subprocess.run(  # noqa: S603 - a fixed interpreter and hook script
        [sys.executable, str(HOOKS / name)],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def asks(result: subprocess.CompletedProcess[str]) -> bool:
    if result.returncode != 0 or not result.stdout.strip():
        return False
    decision: dict[str, Any] = json.loads(result.stdout)["hookSpecificOutput"]
    return bool(decision["permissionDecision"] == "ask")


PAID = [
    "uv run python eval/check_ai_live.py --live",
    "uv run eval/check_ai_live.py --live",
    "uv run python ./eval/check_ai_live.py --live",
    "uv run python eval\\check_ai_live.py --live",
    "uv run --env-file .env.local python eval/run_eval.py --live --filter smoke",
    "python eval/run_eval.py --live --record",
    "cd eval && uv run python check_ai_live.py --live",
    "uv run python - <<'EOF'\nimport anthropic\n"
    "anthropic.Anthropic().messages.create(model='x')\nEOF",
    'uv run python -c "from app.ai.client import ClaudeClient; ClaudeClient(s)"',
    "curl https://api.anthropic.com/v1/messages",
    "uv run python eval/ask_live.py --live",
    "uv run eval/ask_live.py --live --api http://127.0.0.1:8001",
    "uv run python eval\\ask_live.py --live",
]
FREE = [
    "uv run python eval/check_ai_live.py",
    "uv run python eval/run_eval.py --filter smoke",
    "uv run pytest -q tests/test_check_ai_live.py",
    "uv run python eval/ask_live.py",
    "uv run pytest -q tests/test_ask_live.py",
    "uv run pytest -q tests/ai",
    "git status",
    "uv run ruff check .",
]


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize("command", PAID)
def test_every_way_of_starting_a_paid_run_asks_the_owner(tool: str, command: str) -> None:
    assert asks(run_hook("guard_paid_runs.py", tool, command))


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize("command", FREE)
def test_free_commands_pass_without_a_prompt(tool: str, command: str) -> None:
    result = run_hook("guard_paid_runs.py", tool, command)
    assert result.returncode == 0 and result.stdout.strip() == ""


def test_unreadable_input_asks() -> None:
    result = subprocess.run(  # noqa: S603 - a fixed interpreter and hook script
        [sys.executable, str(HOOKS / "guard_paid_runs.py")],
        input="not json",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert asks(result)


@pytest.mark.parametrize(
    "command",
    [
        "Get-Content .env",
        "gc .env",
        "Write-Output $env:ANTHROPIC_API_KEY",
        "${env:SUPABASE_SECRET_KEY}",
        "Get-ChildItem env:",
        "gci env:",
        "dir env:",
        "ls -Force env:",
        "[Environment]::GetEnvironmentVariables()",
        "[System.Environment]::GetEnvironmentVariable('DATABASE_PASSWORD')",
    ],
)
def test_powershell_secret_reads_are_blocked(command: str) -> None:
    result = run_hook("block_secrets.py", "PowerShell", command)
    assert result.returncode == 2
    assert "Blocked by block_secrets hook" in result.stderr


@pytest.mark.parametrize(
    "command",
    ["Get-ChildItem app", "$env:PYTHONUTF8 = '1'", "uv run pytest -q", "Get-Content README.md"],
)
def test_ordinary_powershell_commands_pass(command: str) -> None:
    assert run_hook("block_secrets.py", "PowerShell", command).returncode == 0


@pytest.mark.parametrize("command", ["cat .env", "printenv", "echo $ANTHROPIC_API_KEY"])
def test_bash_secret_reads_are_still_blocked(command: str) -> None:
    assert run_hook("block_secrets.py", "Bash", command).returncode == 2


def test_the_hooks_are_registered_for_both_shells() -> None:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    entries = settings["hooks"]["PreToolUse"]
    by_script = {
        hook["command"].rsplit("/", 1)[-1].strip('"'): entry["matcher"].split("|")
        for entry in entries
        for hook in entry["hooks"]
    }
    assert {"Bash", "PowerShell"} <= set(by_script["block_secrets.py"])
    assert {"Bash", "PowerShell"} <= set(by_script["guard_paid_runs.py"])
