"""Stop hook: lint, type-check and run fast tests once for each new set of Python changes."""
import hashlib
import json
import os
import pathlib
import subprocess
import sys

sys.stderr.reconfigure(encoding="utf-8", errors="replace")
ROOT = pathlib.Path(os.environ.get("CLAUDE_PROJECT_DIR", "."))
data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
if data.get("stop_hook_active"):
    sys.exit(0)  # already blocked once this turn; avoid an endless loop

pyproject = ROOT / "pyproject.toml"
if not pyproject.exists() or "ruff" not in pyproject.read_text(encoding="utf-8"):
    sys.exit(0)  # before Build Guide Step 2.1 there is nothing to check


def run(*cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


status = run("git", "status", "--porcelain", "-uall").stdout
py_changes = [line for line in status.splitlines() if line.rstrip().endswith(".py")]
if not py_changes:
    sys.exit(0)  # no Python changes

# Skip when exactly these changes were already checked (keeps chat-only turns fast).
untracked = [line[3:] for line in py_changes if line.startswith("??")]
untracked_text = "".join(
    (ROOT / p).read_text(encoding="utf-8", errors="replace")
    for p in untracked if (ROOT / p).is_file()
)
blob = run("git", "diff", "HEAD").stdout + status + untracked_text
fingerprint = hashlib.sha256(blob.encode("utf-8")).hexdigest()
state = ROOT / ".claude" / "state" / "quality_gate.sha"
if state.exists() and state.read_text(encoding="utf-8") == fingerprint:
    sys.exit(0)
state.parent.mkdir(parents=True, exist_ok=True)
state.write_text(fingerprint, encoding="utf-8")

checks = [
    ("uv", "run", "ruff", "check", "."),
    ("uv", "run", "mypy", "app"),
    ("uv", "run", "pytest", "-q", "-x", "-m", "not slow and not db"),
]
for cmd in checks:
    result = run(*cmd)
    if result.returncode not in (0, 5):  # pytest exit code 5 = no tests collected yet
        output = (result.stdout + result.stderr)[-3000:]
        print(f"Quality gate failed: {' '.join(cmd)}\n{output}", file=sys.stderr)
        sys.exit(2)
sys.exit(0)
