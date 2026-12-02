"""Fail if overall or critical-package coverage is below target.

Run after: uv run pytest --cov=app --cov-branch --cov-report=json -q
Coverage counts lines and branches together. Packages that do not exist yet are skipped.
"""

import json
import pathlib
import sys

OVERALL_TARGET = 80.0
CRITICAL_TARGETS = {
    "app/analytics": 85.0,
    "app/preparation": 85.0,
    "app/profiling": 85.0,
    "app/auth": 85.0,
    "app/db": 85.0,
    "app/usage": 85.0,
}


def percent(covered: int, total: int) -> float:
    return 100.0 if total == 0 else 100.0 * covered / total


def main() -> int:
    report = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "coverage.json")
    data = json.loads(report.read_text(encoding="utf-8"))
    totals = data["totals"]
    overall = percent(
        totals["covered_lines"] + totals.get("covered_branches", 0),
        totals["num_statements"] + totals.get("num_branches", 0),
    )
    failures = []
    print(f"overall            {overall:6.1f}%  (target {OVERALL_TARGET:.0f}%)")
    if overall < OVERALL_TARGET:
        failures.append("overall")
    for prefix, target in CRITICAL_TARGETS.items():
        covered = total = 0
        for name, info in data["files"].items():
            if name.replace("\\", "/").startswith(prefix + "/"):
                summary = info["summary"]
                covered += summary["covered_lines"] + summary.get("covered_branches", 0)
                total += summary["num_statements"] + summary.get("num_branches", 0)
        if total == 0:
            print(f"{prefix:<18} not yet")
            continue
        value = percent(covered, total)
        print(f"{prefix:<18} {value:6.1f}%  (target {target:.0f}%)")
        if value < target:
            failures.append(prefix)
    if failures:
        print("Below target: " + ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
