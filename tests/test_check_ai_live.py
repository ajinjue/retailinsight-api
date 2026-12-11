"""eval/check_ai_live.py refuses to run without --live first, before loading the SDK."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "eval" / "check_ai_live.py"

# Runs the script's main() and reports whether the Anthropic SDK or app code was imported.
PROBE = "\n".join(
    [
        "import runpy, sys",
        "try:",
        "    runpy.run_path({script!r}, run_name='__main__')",
        "except SystemExit as exc:",
        "    code = exc.code",
        "print('anthropic' in sys.modules, any(m.startswith('app') for m in sys.modules), code)",
    ]
)


@pytest.mark.parametrize("args", [[], ["--dry-run"], ["-v", "--live"], ["live"]])
def test_it_refuses_without_live_as_the_first_argument(args: list[str]) -> None:
    probe = PROBE.format(script=str(SCRIPT))
    done = subprocess.run(  # noqa: S603 - a fixed interpreter and script
        [sys.executable, "-c", probe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        timeout=60,
        check=False,
    )
    assert done.stdout.strip() == "False False 2", done.stderr
    assert "Refusing to run" in done.stderr
    assert "--live" in done.stderr
