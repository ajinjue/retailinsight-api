"""Check that every file in db/migrations has been applied to a database.

Usage:
  uv run python scripts/check_migrations.py --lint        each file records itself (CI, no DB)
  uv run python scripts/check_migrations.py [--env NAME]  compare files with the database

The connection string comes from the environment variable NAME (default DATABASE_URL) or, if it
is not set, from the .env file in the repository root. It is never printed. Use the read-only
migration_checker role for the demo database.
Exit codes: 0 nothing missing; 1 missing migrations or lint errors; 2 could not check.
"""

import argparse
import os
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "db" / "migrations"


def migration_names() -> list[str]:
    return sorted(p.stem for p in MIGRATIONS.glob("*.sql"))


def missing(files: list[str], applied: set[str]) -> list[str]:
    return [name for name in files if name not in applied]


def lint_errors() -> list[str]:
    errors = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        name = re.escape(path.stem)
        pattern = r"insert into ops\.applied_migrations \(name\) values \('" + name + r"'\)"  # noqa: S608 - regex, not SQL
        if not re.search(pattern, text):
            errors.append(f"{path.name} does not record itself in ops.applied_migrations")
    return errors


def read_url(var: str) -> str | None:
    if os.environ.get(var):
        return os.environ[var]
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == var:
                return value.strip().strip('"').strip("'")
    return None


def applied_names(url: str) -> set[str]:
    import psycopg  # project dependency; imported here so --lint needs no database driver

    with psycopg.connect(url, prepare_threshold=None, connect_timeout=10) as conn:
        rows = conn.execute("select name from ops.applied_migrations").fetchall()
    return {row[0] for row in rows}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", default="DATABASE_URL")
    parser.add_argument("--lint", action="store_true")
    args = parser.parse_args()
    if args.lint:
        errors = lint_errors()
        for error in errors:
            print("FAIL", error)
        print("lint: ok" if not errors else f"lint: {len(errors)} problem(s)")
        return 1 if errors else 0
    url = read_url(args.env)
    if not url:
        print(f"{args.env} is not set (environment or .env).")
        return 2
    try:
        applied = applied_names(url)
    except Exception as exc:  # noqa: BLE001 - never print it: may contain connection details
        print(f"Could not read ops.applied_migrations ({type(exc).__name__}).")
        return 2
    gaps = missing(migration_names(), applied)
    for name in gaps:
        print("MISSING", name)
    print("all migrations applied" if not gaps else f"{len(gaps)} migration(s) missing")
    return 1 if gaps else 0


if __name__ == "__main__":
    sys.exit(main())
