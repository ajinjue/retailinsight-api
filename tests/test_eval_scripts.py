"""Each script in eval/ runs as documented (uv run python eval/<script>.py) without --live.

pytest puts the project root on sys.path, which hides a script that cannot import app when
it is run on its own. So each script runs here as a subprocess from the project root, with
PYTHONPATH removed, and must refuse (or dry-run) with its message, never a traceback.
Nothing is paid: without --live no script makes a network call.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_S = 180

# Every script in eval/ and the refusal it prints without --live. A new script must be
# added here (the test below fails until it is).
REFUSALS = {
    "ask_live.py": "This makes real Claude API calls (costs money). Run with --live first.",
    "check_ai_live.py": "Refusing to run: this script makes real, paid Claude API calls.",
}
# Without --live, run_eval.py is a dry run: it prints the counts and the estimate (exit 0).
DRY_RUNS = {"run_eval.py": "Dry run only. Add --live as the first argument"}
# Modules the scripts import (not run on their own); compare.py writes docs/evaluation.md
# and is tested through its functions in tests/eval.
MODULES = {
    "clock.py",
    "compare.py",
    "costs.py",
    "detectors.py",
    "evaluate.py",
    "injection_data.py",
    "items.py",
    "numbers_check.py",
    "report.py",
    "rescore.py",
    "scoring.py",
    "scripted.py",
    "world.py",
}


def _run(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "ANTHROPIC_API_KEY")}
    return subprocess.run(  # noqa: S603 - this interpreter and a script of this repository
        [sys.executable, str(Path("eval") / script), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT_S,
        check=False,
    )


def test_every_eval_script_is_listed() -> None:
    scripts = {p.name for p in (ROOT / "eval").glob("*.py") if p.name != "__init__.py"}
    assert scripts == set(REFUSALS) | set(DRY_RUNS) | MODULES


@pytest.mark.parametrize("script", sorted(REFUSALS))
def test_a_script_run_as_documented_refuses_without_live(script: str) -> None:
    done = _run(script)
    output = done.stdout + done.stderr
    assert "Traceback" not in output, output
    assert done.returncode == 2
    assert REFUSALS[script] in output


def test_run_eval_without_live_is_a_dry_run() -> None:
    done = _run("run_eval.py", "--filter", "smoke")
    output = done.stdout + done.stderr
    assert "Traceback" not in output, output
    assert done.returncode == 0
    assert DRY_RUNS["run_eval.py"] in output
    assert "nothing is called and no key is read" in output
    assert "3 scored, 0 French variants (formatting), 0 skipped" in output


def test_run_eval_refuses_live_anywhere_but_first() -> None:
    done = _run("run_eval.py", "--filter", "smoke", "--live")
    assert done.returncode == 2
    assert "--live must be the first argument" in done.stderr
