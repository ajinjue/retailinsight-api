"""Generate the frontend API types, or check that the Lovable frontend's copy matches the backend.

Usage:
  uv run python scripts/check_frontend_types.py --write build/types.ts    file to paste into Lovable
  uv run python scripts/check_frontend_types.py                           compare (WEB_TYPES_URL)
  uv run python scripts/check_frontend_types.py --web-path PATH           compare with a local clone
  uv run python scripts/check_frontend_types.py --generated FILE ...      compare an existing file

Types are generated from openapi.json with openapi-typescript pinned in e2e/package-lock.json (run
npm ci --prefix e2e once), so generating and checking always use the same version. WEB_TYPES_URL is
the raw URL of src/lib/api/types.ts on the web repository's main branch. Only reads the frontend.
Exit codes: 0 match; 1 mismatch; 2 could not check. Standard library only.
"""

import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SPEC = ROOT / "openapi.json"
HINT = (
    "The Lovable frontend's src/lib/api/types.ts does not match openapi.json. Run "
    "/regenerate-api-types in Claude Code and paste build/types.ts into Lovable."
)


def normalise(text: str) -> str:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip() + "\n"


def generate(out: pathlib.Path) -> bool:
    npm = shutil.which("npm")
    if not npm:
        print("npm not found: install Node.js 20 or newer.")
        return False
    if not (ROOT / "e2e" / "node_modules" / "openapi-typescript").exists():
        print("openapi-typescript is not installed: run npm ci --prefix e2e first.")
        return False
    if not SPEC.exists():
        print("openapi.json not found: run uv run python scripts/export_openapi.py first.")
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        npm,
        "exec",
        "--prefix",
        str(ROOT / "e2e"),
        "--",
        "openapi-typescript",
        str(SPEC),
        "-o",
        str(out),
    ]
    result = subprocess.run(
        cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        print("openapi-typescript failed:", (result.stdout + result.stderr)[-1000:])
        return False
    return True


def frontend_copy(web_path: str | None, web_url: str | None) -> str | None:
    if web_path:
        path = pathlib.Path(web_path)
        if not path.exists():
            print(f"{path} not found.")
            return None
        return path.read_text(encoding="utf-8")
    if not web_url:
        print("Set WEB_TYPES_URL (or pass --web-url / --web-path).")
        return None
    try:
        with urllib.request.urlopen(web_url, timeout=20) as resp:
            return resp.read().decode("utf-8")
    except OSError as exc:
        print(f"Could not download the frontend types ({type(exc).__name__}).")
        return None


def first_difference(a: str, b: str) -> int:
    a_lines, b_lines = a.split("\n"), b.split("\n")
    for number, (left, right) in enumerate(zip(a_lines, b_lines, strict=False), start=1):
        if left != right:
            return number
    return min(len(a_lines), len(b_lines)) + 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", help="write generated types to this path and stop")
    parser.add_argument("--generated", help="compare this already generated file")
    parser.add_argument("--web-path")
    parser.add_argument("--web-url", default=os.environ.get("WEB_TYPES_URL"))
    args = parser.parse_args()
    if args.write:
        ok = generate(ROOT / args.write)
        print(f"wrote {args.write}" if ok else "could not generate types")
        return 0 if ok else 2
    if args.generated:
        expected = pathlib.Path(args.generated).read_text(encoding="utf-8")
    else:
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "types.ts"
            if not generate(target):
                return 2
            expected = target.read_text(encoding="utf-8")
    actual = frontend_copy(args.web_path, args.web_url)
    if actual is None:
        return 2
    if normalise(expected) == normalise(actual):
        print("frontend types match openapi.json")
        return 0
    line = first_difference(normalise(expected), normalise(actual))
    print(f"MISMATCH (first difference at line {line}). {HINT}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
