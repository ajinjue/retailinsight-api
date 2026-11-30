"""SessionStart hook: print project state so every Claude Code session starts with it."""
import os
import pathlib
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = pathlib.Path(os.environ.get("CLAUDE_PROJECT_DIR", "."))


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
    return result.stdout.strip()


lines = ["## Session context (from .claude/hooks/session_context.py)",
         f"Branch: {git('branch', '--show-current') or 'unknown'}"]

status = ROOT / "docs" / "STATUS.md"
if status.exists():
    lines.append(status.read_text(encoding="utf-8").split("## Phase log")[0].strip()[:1500])

# Warn when API code changed after openapi.json was last committed.
spec_time = git("log", "-1", "--format=%ct", "--", "openapi.json")
api_time = git("log", "-1", "--format=%ct", "--", "app/api", "app/schemas")
api_dirty = git("status", "--porcelain", "--", "app/api", "app/schemas")
if spec_time and (api_dirty or (api_time and int(api_time) > int(spec_time))):
    lines.append("Note: API code changed since openapi.json was generated. "
                 "Run /regenerate-api-types.")

debt = ROOT / "docs" / "tech-debt.md"
if debt.exists():
    open_items = [ln for ln in debt.read_text(encoding="utf-8").splitlines()
                  if ln.startswith("| TD-") and "| open |" in ln.lower()]
    if open_items:
        lines.append(f"Open tech-debt items: {len(open_items)} (docs/tech-debt.md)")

print("\n".join(lines))
