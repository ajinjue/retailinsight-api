"""Tracked text files under docs/, deploy/ and .github/ contain no control characters.

Only tab, line feed and carriage return are allowed. A BEL (\\u0007) once replaced the "\\a" in
"deploy\\artifact-registry-cleanup.json" in docs/step-8-2-cloud-run.md (PR #97 review,
2027-01-02): the line looked right on screen but the command could not find the file.

Files are listed with git ls-files, so untracked scratch files do not count. Files with a binary
suffix are skipped; every other file must be UTF-8 and clean.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("docs", "deploy", ".github")
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf"}
# C0 controls except tab, line feed and carriage return; DEL; C1 controls.
CONTROL = re.compile("[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]")


def _tracked_text_files() -> list[str]:
    git = shutil.which("git")
    assert git, "git is needed to list the tracked files"
    listing = subprocess.run(  # noqa: S603 - fixed arguments, git from PATH
        [git, "ls-files", "-z", "--", *FOLDERS], cwd=ROOT, capture_output=True, check=True
    )
    names = [name for name in listing.stdout.decode("utf-8").split("\0") if name]
    return [name for name in names if Path(name).suffix.lower() not in BINARY_SUFFIXES]


def control_characters(name: str, text: str) -> list[str]:
    """One message per control character: file, line number and character code."""
    found = []
    for number, line in enumerate(text.split("\n"), start=1):
        for match in CONTROL.finditer(line):
            found.append(f"{name}:{number}: U+{ord(match.group()):04X}")
    return found


def test_tracked_text_files_have_no_control_characters() -> None:
    names = _tracked_text_files()
    assert any(name.startswith("docs/") for name in names)
    assert any(name.startswith("deploy/") for name in names)
    assert any(name.startswith(".github/") for name in names)
    found = []
    for name in names:
        text = (ROOT / name).read_bytes().decode("utf-8")
        found.extend(control_characters(name, text))
    assert found == []


def test_negative_control_bel_is_reported_with_file_line_and_code() -> None:
    bel = chr(7)
    text = "first line\r\nsecond\tline\n--policy=deploy" + bel + "rtifact.json\n"
    assert control_characters("docs/example.md", text) == ["docs/example.md:3: U+0007"]


def test_tab_line_feed_and_carriage_return_are_allowed() -> None:
    assert control_characters("docs/example.md", "a\tb\r\nc\nd\r\n") == []


def test_other_control_characters_are_reported() -> None:
    text = chr(0) + chr(27) + "\n" + chr(127) + chr(0x85) + "\n"
    assert control_characters("x", text) == [
        "x:1: U+0000",
        "x:1: U+001B",
        "x:2: U+007F",
        "x:2: U+0085",
    ]
