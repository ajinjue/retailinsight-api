"""PostToolUse hook: format and lint each Python file Claude Code edits."""

import json
import os
import pathlib
import subprocess
import sys

sys.stderr.reconfigure(encoding="utf-8", errors="replace")
ROOT = pathlib.Path(os.environ.get("CLAUDE_PROJECT_DIR", "."))
data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
path = (data.get("tool_input") or {}).get("file_path", "")
if not path.endswith(".py"):
    sys.exit(0)


def run(*cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd), cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


# Stay quiet until the uv project with ruff exists (before Build Guide Step 2.1).
pyproject = ROOT / "pyproject.toml"
if not pyproject.exists() or "ruff" not in pyproject.read_text(encoding="utf-8"):
    sys.exit(0)

# Fix before formatting: a fix (such as a removed import) can leave formatting dirty.
# The final check reports only what the fix and the formatter could not resolve.
run("uv", "run", "ruff", "check", "--fix", path)
run("uv", "run", "ruff", "format", path)
result = run("uv", "run", "ruff", "check", path)
if result.returncode != 0:
    # Exit code 2 sends the remaining lint errors back to Claude to fix.
    print((result.stdout + result.stderr)[-2000:], file=sys.stderr)
    sys.exit(2)
sys.exit(0)
