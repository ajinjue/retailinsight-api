"""Each script in eval/ runs as documented (uv run python eval/<script>.py) without --live.

pytest puts the project root on sys.path, which hides a script that cannot import app when
it is run on its own. So each script runs here as a subprocess from the project root, with
PYTHONPATH removed, and must refuse with exit code 2 and its message, never a traceback.
Nothing is paid: without --live no script makes a network call.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_S = 60

# Every script in eval/ and the refusal it prints without --live. A new script must be
# added here (the test below fails until it is).
REFUSALS = {
    "ask_live.py": "This makes real Claude API calls (costs money). Run with --live first.",
    "check_ai_live.py": "Refusing to run: this script makes real, paid Claude API calls.",
}


def test_every_eval_script_is_listed() -> None:
    scripts = {p.name for p in (ROOT / "eval").glob("*.py") if p.name != "__init__.py"}
    assert scripts == set(REFUSALS)


@pytest.mark.parametrize("script", sorted(REFUSALS))
def test_a_script_run_as_documented_refuses_without_live(script: str) -> None:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run(  # noqa: S603 - this interpreter and a script of this repository
        [sys.executable, str(Path("eval") / script)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT_S,
        check=False,
    )
    output = done.stdout + done.stderr
    assert "Traceback" not in output, output
    assert done.returncode == 2
    assert REFUSALS[script] in output
