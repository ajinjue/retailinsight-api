"""PreToolUse hook: stop Claude Code from reading or printing secrets. Fails closed."""

import json
import re
import sys

sys.stderr.reconfigure(encoding="utf-8", errors="replace")
try:
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
except Exception as exc:  # noqa: BLE001 - unreadable input: block rather than allow silently
    print(f"block_secrets hook could not read its input ({exc}); action blocked.", file=sys.stderr)
    sys.exit(2)

tool = data.get("tool_name", "")
args = data.get("tool_input") or {}
text = " ".join(str(args.get(k, "")) for k in ("file_path", "path", "pattern", "command"))
text = re.sub(r"\.env\.example", "", text)  # the example file is allowed

SECRET_FILES = re.compile(
    r"(^|[\s/\\\"'=])\.env(\.[\w-]+)?\b|\.pem\b"
    r"|(^|[\s/\\])secrets?[/\\]|service[-_]?account\S*\.json",
    re.IGNORECASE,
)
SECRET_PRINT = re.compile(
    r"\bprintenv\b|^\s*(env|set)\s*$|echo\s+[\"']?\$\{?\w*(KEY|SECRET|TOKEN|PASSWORD)",
    re.IGNORECASE,
)

command = str(args.get("command", ""))
if SECRET_FILES.search(text) or (tool == "Bash" and SECRET_PRINT.search(command)):
    print(
        f"Blocked by block_secrets hook: {tool} would expose a secret. "
        "Use .env.example or app/config.py instead.",
        file=sys.stderr,
    )
    sys.exit(2)
sys.exit(0)
