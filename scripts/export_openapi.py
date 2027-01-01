"""Write the FastAPI OpenAPI schema to openapi.json in the repository root.

Usage: uv run python scripts/export_openapi.py [--check]
The file is written deterministically (sorted keys, LF line endings, trailing newline) so it is
identical on Windows and Linux. --check compares instead of writing (CI fails on a stale file).
Uses dummy settings: building the schema contacts no external service.
Exit codes: 0 written or up to date; 1 out of date (--check).
"""

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.factory import create_app  # noqa: E402

OUT = ROOT / "openapi.json"
DUMMY = {
    "app_env": "production",
    "cors_origins": "https://example.lovable.app",
    "supabase_url": "https://example.supabase.co",
    "supabase_secret_key": "export-not-a-key",
    # Production settings must name one Supabase project (TD-117); nothing connects here.
    "database_url": "postgresql://postgres.example:export@aws-0-example.pooler.supabase.com:6543/postgres",
    "anthropic_api_key": "export-not-a-key",
}


def render() -> str:
    settings = Settings(_env_file=None, **DUMMY)  # type: ignore[arg-type]
    schema = create_app(settings).openapi()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = render()
    if args.check:
        current = OUT.read_text(encoding="utf-8").replace("\r\n", "\n") if OUT.exists() else ""
        if current != text:
            print("openapi.json is out of date: run uv run python scripts/export_openapi.py")
            return 1
        print("openapi.json is up to date")
        return 0
    with OUT.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print(f"wrote {OUT.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
