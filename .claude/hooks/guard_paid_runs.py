"""PreToolUse hook: a real (paid) Claude API call always needs the owner's approval.

The "ask" permission rules in .claude/settings.json match commands by prefix, so a variant
("uv run eval/check_ai_live.py --live", a backslash path, "uv run --env-file ... python
eval/run_eval.py --live", a script piped into "python -") could fall through to a broader
allow rule and run without a prompt (security review of step 5.1a, M3). This hook looks at
the whole command, for Bash and PowerShell alike, and answers "ask" when it may make a real
API call:
- any paid script (run_eval, check_ai_live, ask_live) with --live anywhere in the command;
- inline Python that builds an Anthropic client or calls the Messages API.
Everything else passes untouched. Fails closed: unreadable input asks too.
"""

import json
import re
import sys

sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PAID_SCRIPT = re.compile(r"(?:run_eval|check_ai_live|ask_live)(?:\.py)?\b", re.IGNORECASE)
LIVE_FLAG = re.compile(r"(?<![\w-])--live\b")
INLINE_CALL = re.compile(
    r"\banthropic\.(?:Anthropic|AsyncAnthropic)\s*\(|\bClaudeClient\s*\(|"
    r"\bmessages\.(?:create|stream|parse)\s*\(|api\.anthropic\.com",
)


def decision(reason: str) -> None:
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }
    }
    sys.stdout.write(json.dumps(out))
    sys.exit(0)


try:
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
except Exception:  # noqa: BLE001 - unreadable input: ask rather than allow silently
    decision("guard_paid_runs could not read the command; confirm it makes no paid API call.")

command = str((data.get("tool_input") or {}).get("command", ""))
if PAID_SCRIPT.search(command) and LIVE_FLAG.search(command):
    decision("Real Claude API call (costs money): only the owner approves --live runs.")
if INLINE_CALL.search(command):
    decision("This command may call the Claude API directly (costs money): owner approval needed.")
sys.exit(0)
