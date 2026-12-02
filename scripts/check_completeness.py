r"""Fail if AI-generated code left unfinished or machine-specific pieces in app/.

Usage: uv run python scripts/check_completeness.py [--path app]
Flags: NotImplementedError; TODO/FIXME/XXX/HACK or a complexity noqa without a TD-nnn id;
TD ids missing from or closed in docs/tech-debt.md; breakpoint() and pdb; absolute paths from
one machine (C:\Users\..., /Users/..., /home/...); localhost or 127.0.0.1 outside app/config.py.
Deterministic and free: CI runs it on every push.
Exit codes: 0 clean; 1 findings.
"""

import argparse
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
RULES = [
    ("unfinished code", re.compile(r"\bNotImplementedError\b")),
    ("debugger left in", re.compile(r"\bbreakpoint\(\)|\bpdb\.set_trace\(")),
    (
        "machine-specific path",
        re.compile(r"[A-Za-z]:\\\\?Users\\\\?|/Users/[A-Za-z]|/home/[A-Za-z]"),
    ),
]
MARKER = re.compile(r"#.*\b(TODO|FIXME|XXX|HACK)\b(?P<rest>.*)")
COMPLEXITY_NOQA = re.compile(r"noqa:\s*(C901|PLR09\d\d)")
TD_ID = re.compile(r"\bTD-\d{3}\b")
LOCAL = re.compile(r"\blocalhost\b|127\.0\.0\.1")


def open_debt_ids() -> set[str]:
    register = ROOT / "docs" / "tech-debt.md"
    if not register.exists():
        return set()
    ids = set()
    for line in register.read_text(encoding="utf-8").splitlines():
        cells = [c.strip().lower() for c in line.split("|")]
        if line.startswith("| TD-") and "open" in cells:
            ids.add(line.split("|")[1].strip())
    return ids


def scan(base: pathlib.Path) -> list[str]:
    findings = []
    debt = open_debt_ids()
    for path in sorted(base.rglob("*.py")):
        inside = path.is_relative_to(ROOT)
        rel = path.relative_to(ROOT).as_posix() if inside else path.as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for label, rule in RULES:
                if rule.search(line):
                    findings.append(f"{rel}:{number}: {label}")
            marker = MARKER.search(line) or COMPLEXITY_NOQA.search(line)
            if marker:
                ids = TD_ID.findall(line)
                if not ids:
                    findings.append(f"{rel}:{number}: {marker.group(1)} without a TD-nnn id")
                for td in ids:
                    if td not in debt:
                        findings.append(f"{rel}:{number}: {td} is not open in docs/tech-debt.md")
            if LOCAL.search(line) and not rel.endswith("app/config.py"):
                findings.append(f"{rel}:{number}: localhost outside app/config.py")
    return findings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--path", default="app")
    base = (ROOT / parser.parse_args().path).resolve()
    if not base.exists():
        print(f"{base.name}/ does not exist yet: nothing to check.")
        return 0
    findings = scan(base)
    for finding in findings:
        print("FAIL", finding)
    print("completeness: ok" if not findings else f"completeness: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
