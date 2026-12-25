"""Check the behaviour fingerprints. A refactor must leave every one of them unchanged.

Usage: uv run python scripts/fingerprints.py [--base <git ref>]   (default base: HEAD)
Exit 0 if every available fingerprint is unchanged, 1 otherwise. Checks whose script or files do
not exist yet are reported as "not yet" and do not fail. Git compares files after normalising line
endings (see .gitattributes), so results are the same on Windows, macOS and Linux.
"""

import argparse
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

# (name, files that must not differ from the base, generator check command, file the command needs)
CHECKS = [
    (
        "API contract",
        ["openapi.json"],
        ["uv", "run", "python", "scripts/export_openapi.py", "--check"],
        "scripts/export_openapi.py",
    ),
    (
        "Prompts and tool schemas",
        ["app/ai/prompt_versions.json"],
        ["uv", "run", "pytest", "-q", "tests/test_prompt_version.py"],
        "tests/test_prompt_version.py",
    ),
    (
        "Analytics results",
        ["eval/answer_key.json"],
        ["uv", "run", "python", "scripts/compute_answer_key.py", "--check"],
        "scripts/compute_answer_key.py",
    ),
    (
        "Grounding check",
        ["tests/grounding_corpus"],
        ["uv", "run", "python", "scripts/grounding_corpus.py", "--check"],
        "scripts/grounding_corpus.py",
    ),
    ("Profiling and test fixtures", ["tests/fixtures"], None, None),
    ("Database schema", ["db/migrations"], None, None),
]


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


def changed_files(base: str, paths: list[str]) -> list[str]:
    existing = [p for p in paths if (ROOT / p).exists()]
    if not existing:
        return []
    diff = run(["git", "diff", "--name-only", base, "--", *existing]).stdout.split()
    untracked_cmd = ["git", "ls-files", "--others", "--exclude-standard", "--", *existing]
    untracked = run(untracked_cmd).stdout.split()
    return sorted(set(diff + untracked))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="HEAD")
    base = parser.parse_args().base
    any_changed = False
    for name, paths, cmd, needs in CHECKS:
        exists = any((ROOT / p).exists() for p in paths) or (needs and (ROOT / needs).exists())
        if not exists:
            print(f"not yet    {name}")
            continue
        changed = changed_files(base, paths)
        problem = ""
        if changed:
            problem = "changed: " + ", ".join(changed)
        elif cmd and needs and (ROOT / needs).exists():
            result = run(cmd)
            if result.returncode != 0:
                problem = "generated output differs from the committed file"
        if problem:
            any_changed = True
            print(f"CHANGED    {name}  ({problem})")
        else:
            print(f"unchanged  {name}")
    if any_changed:
        print("At least one fingerprint changed: this is a behaviour change, not a pure refactor.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
