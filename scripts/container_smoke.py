"""Build the production container image and check it before it ships (step 8.1).

Usage: python scripts/container_smoke.py [--image NAME] [--workdir /app] [--port 18080]

Standard library only, so CI runs it without installing the project. Needs Docker: it runs in
the CI job "container (docker smoke)" on Ubuntu (the owner's PC does not run Docker Desktop).

Checks:
1. Contents: /app holds only app/ and .venv/; the files under /app/app are exactly the files
   git tracks under app/ minus CLAUDE.md; no development material, CLAUDE.md or .env file
   anywhere under /app; the image does not run as root.
2. Secrets: no secret-looking variable in the image (the base image's public names are allowed
   by exact name), no build arguments, no dummy setting value in any file or the history, and
   no credential-shaped string (Anthropic or Supabase key, JWT, Postgres URL with a password)
   in the history or in files outside the installed Python (scanned as root).
3. Runtime files, with no network: America/Toronto resolves (tzdata), and every prompt file
   loads with the hashes recorded for the default PROMPT_VERSION.
4. Startup with --network none and dummy settings: /health answers 200 from inside the
   container (startup and /health need no outside connection), and uvicorn is PID 1.
5. Clean stop: docker stop (SIGTERM) finishes in under 10 s with exit code 0 or 143 (uvicorn
   re-raises the signal after a graceful shutdown), "Application shutdown complete" logged, no
   OOM kill.
6. Port: a second run with PORT=9090 published to the host answers /health from the host
   (listens on 0.0.0.0 and follows $PORT, as Cloud Run needs).
It reports the image size and the memory used at rest (also to the GitHub job summary).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DUMMY_ENV = {
    "APP_ENV": "smoke",
    "CORS_ORIGINS": "http://localhost:8080",
    # A reserved name (RFC 2606): even a networked run can never reach a real host.
    "SUPABASE_URL": "https://smoke.invalid",
    "SUPABASE_SECRET_KEY": "smoke-not-a-key",
    "DATABASE_URL": "postgresql://smoke:smoke@smoke.invalid:5432/smoke",
    "ANTHROPIC_API_KEY": "smoke-not-a-key",
}
# The secret dummies must never be baked into the image: they exist only at docker run time.
DUMMY_VALUES = sorted(
    {DUMMY_ENV[name] for name in ("SUPABASE_SECRET_KEY", "DATABASE_URL", "ANTHROPIC_API_KEY")}
)
# Shapes of real credentials, joined at run time so the secret scan of this file stays quiet:
# Anthropic and Supabase keys, a JWT, a Postgres URL with a password. Whole shapes (prefix and
# a long body), so documentation that names a prefix (app/storage/client.py) does not match.
_BODY = "[A-Za-z0-9_-]{20,}"
SECRET_SHAPES = [
    "sk" + "-ant-" + _BODY,
    "sb" + "_secret_" + _BODY,
    "eyJhbGci" + "Oi[A-Za-z0-9_-]{10,}[.][A-Za-z0-9_-]{10,}",
    "postgres(ql)?://[^:@/ ]+:[^@/ ]+@",
]
# Files are searched as root over the whole file system except the kernel's views; the shapes
# scan also skips the installed Python and the venv, whose documentation holds examples.
KERNEL_DIRS = ("proc", "sys", "dev")
PYTHON_DIRS = ("python3.12", ".venv")
MUST_NOT_SHIP = [
    ".claude",
    ".mcp.json",
    "CLAUDE.md",
    "tests",
    "docs",
    "eval",
    "db",
    "e2e",
    "sample-data",
    "scripts",
    ".github",
    ".git",
    ".env",
]
EXPECTED_TOP_LEVEL = {"app", ".venv"}
# Public variables set by python:3.12-slim (GPG_KEY is the release signing key's public id).
BASE_IMAGE_ENV = {"PATH", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256"}
OWN_ENV = {"PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE", "PORT"}
SECRET_WORDS = ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "CREDENTIAL", "DATABASE_URL", "SHA")
BUILD_ARG_STEP = re.compile(r"(^|RUN )\|\d+ ")
STOP_LIMIT_S = 10.0
CLEAN_EXIT_CODES = {0, 143}  # 143 = 128 + SIGTERM, re-raised by uvicorn after a clean shutdown

RUNTIME_CHECK = """
import datetime, importlib.util, json
from zoneinfo import ZoneInfo
from app.analytics.params import resolve_time_zone
from app.ai.context import PROMPTS, load_prompt
from app.ai.prompt_version import current_hashes, recorded
from app.config import Settings

tz = ZoneInfo("America/Toronto")
winter = datetime.datetime(2026, 1, 15, 12, tzinfo=tz).utcoffset()
summer = datetime.datetime(2026, 7, 15, 12, tzinfo=tz).utcoffset()
zone, warnings = resolve_time_zone("America/Toronto")
prompts = sorted(p.name for p in PROMPTS.glob("*.md"))
version = Settings.model_fields["prompt_version"].default
print(json.dumps({
    "tzdata_package": importlib.util.find_spec("tzdata") is not None,
    "toronto_offsets_h": [winter.total_seconds() / 3600, summer.total_seconds() / 3600],
    "resolve_warnings": len(warnings),
    "resolved": str(zone),
    "prompts": {name: len(load_prompt(name)) for name in prompts},
    "prompt_version": version,
    "hashes_match": recorded().get(version) == current_hashes(),
}))
"""
HEALTH_PROBE = (
    "import urllib.request,sys;"
    "r=urllib.request.urlopen('http://127.0.0.1:%s/health',timeout=3);"
    "sys.exit(0 if r.status==200 else 1)"
)


def docker(*args: str, timeout: float = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def engine_ready() -> bool:
    try:
        if docker("info").returncode != 0:
            print("Docker is installed but its engine is not running.")
            return False
    except FileNotFoundError:
        print("Docker is not installed or not on PATH.")
        return False
    return True


def env_args(port: str) -> list[str]:
    env = {**DUMMY_ENV, "PORT": port}
    return [part for key, value in env.items() for part in ("-e", f"{key}={value}")]


def tracked_app_files() -> set[str]:
    listing = subprocess.run(
        ["git", "ls-files", "-z", "app"], capture_output=True, check=True, timeout=60
    )
    names = listing.stdout.decode("utf-8").split("\0")
    return {name for name in names if name and not name.endswith("/CLAUDE.md")}


def content_problems(image: str, workdir: str) -> list[str]:
    names = " ".join(MUST_NOT_SHIP)
    probe = docker(
        "run", "--rm", "--network", "none", "--entrypoint", "sh", "-w", workdir, image, "-c",
        "set -e; "
        f'for p in {names}; do if [ -e "$p" ]; then echo "shipped:$p"; fi; done; '
        "ls -A | sed 's/^/top:/'; "
        "find . \\( -name CLAUDE.md -o -name '.env*' \\) -print | sed 's/^/found:/'; "
        "find app -type f -print | sed 's/^/file:/'",
    )  # fmt: skip
    if probe.returncode != 0:
        return [f"could not list the image contents: {probe.stderr.strip()}"]
    lines = probe.stdout.split()
    shipped = {line[5:] for line in lines if line.startswith("file:")}
    expected = tracked_app_files()
    problems = [f"file in image but not tracked by git: {n}" for n in sorted(shipped - expected)]
    problems += [f"tracked file missing from image: {n}" for n in sorted(expected - shipped)]
    problems += [
        f"development material in image: {line[8:]}"
        for line in lines
        if line.startswith("shipped:")
    ]
    problems += [f"file must not ship: {line[6:]}" for line in lines if line.startswith("found:")]
    top = {line[4:] for line in lines if line.startswith("top:")}
    if top != EXPECTED_TOP_LEVEL:
        problems.append(f"{workdir} holds {sorted(top)}, expected {sorted(EXPECTED_TOP_LEVEL)}")
    user = docker("inspect", "--format", "{{.Config.User}}", image).stdout.strip()
    if user.split(":")[0] in ("", "0", "root"):
        problems.append("image runs as root (set a non-root USER in the Dockerfile)")
    return problems


def secret_problems(image: str) -> list[str]:
    config = json.loads(docker("inspect", "--format", "{{json .Config}}", image).stdout)
    problems = []
    for entry in config.get("Env") or []:
        name, _, value = entry.partition("=")
        if any(dummy in value for dummy in DUMMY_VALUES):
            problems.append(f"dummy setting value baked into variable {name}")
        allowed = name in BASE_IMAGE_ENV | OWN_ENV  # exact names only
        if not allowed and any(word in name.upper() for word in SECRET_WORDS):
            problems.append(f"secret-looking variable in the image: {name}")
    history = docker("history", "--no-trunc", "--format", "{{.CreatedBy}}", image).stdout
    if any(dummy in history for dummy in DUMMY_VALUES):
        problems.append("a dummy setting value appears in the image history")
    # A RUN with build arguments is recorded as "|N NAME=value ..." (BuildKit: "RUN |N ...").
    if any(BUILD_ARG_STEP.search(line) for line in history.splitlines()):
        problems.append("the image was built with build arguments")
    dummies = ["-F", *(part for value in DUMMY_VALUES for part in ("-e", value))]
    shapes = ["-E", *(part for shape in SECRET_SHAPES for part in ("-e", shape))]
    problems += file_scan(image, dummies, KERNEL_DIRS)  # everything, the venv included
    problems += file_scan(image, shapes, KERNEL_DIRS + PYTHON_DIRS)
    history_shapes = re.compile("|".join(SECRET_SHAPES))
    if history_shapes.search(history):
        problems.append("a credential-shaped string appears in the image history")
    return problems


def file_scan(image: str, patterns: list[str], skip_dirs: tuple[str, ...]) -> list[str]:
    """grep / as root (no file is skipped as unreadable); exit 2 (an error) fails the check."""
    skip = [f"--exclude-dir={name}" for name in skip_dirs]
    scan = docker(
        "run", "--rm", "--network", "none", "--user", "0", "--entrypoint", "grep", image,
        "-rlsI", *skip, *patterns, "/",
    )  # fmt: skip
    if scan.returncode not in (0, 1):
        return [f"file scan failed (grep exit {scan.returncode}): {scan.stderr[-400:]}"]
    return [f"secret or dummy value in file {path}" for path in scan.stdout.split()]


def runtime_problems(image: str) -> list[str]:
    run = docker(
        "run", "--rm", "--network", "none", "--entrypoint", "python", image, "-c", RUNTIME_CHECK
    )
    if run.returncode != 0:
        return [f"runtime file check failed: {run.stderr.strip()[-800:]}"]
    facts = json.loads(run.stdout.strip().splitlines()[-1])
    print("runtime files:", json.dumps(facts))
    problems = []
    if not facts["tzdata_package"]:
        problems.append("the tzdata package is not installed")
    if facts["toronto_offsets_h"] != [-5.0, -4.0]:
        problems.append(f"America/Toronto offsets wrong: {facts['toronto_offsets_h']}")
    if facts["resolve_warnings"] or facts["resolved"] != "America/Toronto":
        problems.append("resolve_time_zone('America/Toronto') fell back with a warning")
    if not facts["prompts"] or not all(facts["prompts"].values()):
        problems.append(f"prompt files missing or empty: {facts['prompts']}")
    if not facts["hashes_match"]:
        problems.append(f"prompt hashes differ from those recorded for {facts['prompt_version']}")
    return problems


def wait_healthy_inside(container: str, port: str, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        probe = docker("exec", container, "python", "-c", HEALTH_PROBE % port, timeout=10)
        if probe.returncode == 0:
            return True
        time.sleep(1)
    return False


def memory_at_rest(container: str) -> str:
    time.sleep(3)  # let startup settle
    stats = docker("stats", "--no-stream", "--format", "{{.MemUsage}}", container).stdout.strip()
    return stats.split("/")[0].strip() if stats else "unknown"


def stop_problems(container: str) -> tuple[list[str], float]:
    started = time.monotonic()
    docker("stop", "-t", str(int(STOP_LIMIT_S)), container, timeout=30)
    elapsed = time.monotonic() - started
    state = json.loads(docker("inspect", "--format", "{{json .State}}", container).stdout)
    logs = docker("logs", container)
    output = logs.stdout + logs.stderr
    problems = []
    if elapsed >= STOP_LIMIT_S:
        problems.append(f"stop took {elapsed:.1f} s (limit {STOP_LIMIT_S:.0f} s)")
    if state.get("ExitCode") not in CLEAN_EXIT_CODES:
        problems.append(f"exit code {state.get('ExitCode')} (expected 0 or 143; 137 = killed)")
    if state.get("OOMKilled"):
        problems.append("the container was killed for running out of memory")
    if "Application shutdown complete" not in output:
        problems.append("no 'Application shutdown complete' in the logs")
    if problems:
        print("Last log lines:\n" + "\n".join(output.splitlines()[-40:]))
    return problems, elapsed


def isolated_run(image: str, timeout: float) -> tuple[list[str], dict[str, str]]:
    """Start with no network at all, check /health and PID 1, rest, then stop with SIGTERM."""
    started = docker("run", "-d", "--network", "none", *env_args("8080"), image)
    if started.returncode != 0:
        return [f"container did not start: {started.stderr.strip()}"], {}
    container = started.stdout.strip()
    facts: dict[str, str] = {}
    try:
        if not wait_healthy_inside(container, "8080", timeout):
            logs = docker("logs", "--tail", "40", container)
            print(logs.stdout + logs.stderr)
            return ["/health did not answer 200 with no network"], facts
        # A shebang script runs as "python .../uvicorn": PID 1 must be that, never a shell.
        argv = docker("exec", container, "cat", "/proc/1/cmdline").stdout.split("\0")
        program = argv[0].rsplit("/", 1)[-1]
        is_uvicorn = program.startswith("python") and argv[1:2] and argv[1].endswith("/uvicorn")
        problems = [] if is_uvicorn else [f"PID 1 is not uvicorn: {' '.join(argv).strip()}"]
        facts["memory_at_rest"] = memory_at_rest(container)
        stopped, elapsed = stop_problems(container)
        facts["stop_s"] = f"{elapsed:.1f}"
        return problems + stopped, facts
    finally:
        docker("rm", "-f", container)


def published_port_problems(image: str, host_port: int, timeout: float) -> list[str]:
    """PORT=9090 published to the host: the app listens on 0.0.0.0 and follows $PORT."""
    started = docker("run", "-d", "--rm", "-p", f"{host_port}:9090", *env_args("9090"), image)
    if started.returncode != 0:
        return [f"container did not start: {started.stderr.strip()}"]
    container = started.stdout.strip()
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            try:
                url = f"http://127.0.0.1:{host_port}/health"
                with urllib.request.urlopen(url, timeout=3) as resp:
                    if resp.status == 200:
                        return []
            except OSError:
                time.sleep(1)
        logs = docker("logs", "--tail", "40", container)
        print(logs.stdout + logs.stderr)
        return ["/health on PORT=9090 did not answer from the host"]
    finally:
        docker("stop", container, timeout=30)


def report(image: str, facts: dict[str, str]) -> None:
    size = int(docker("image", "inspect", "--format", "{{.Size}}", image).stdout.strip() or 0)
    lines = [
        f"image size: {size / 1_000_000:.0f} MB ({size} bytes)",
        f"memory at rest: {facts.get('memory_at_rest', 'unknown')}",
        f"stop after SIGTERM: {facts.get('stop_s', 'unknown')} s",
    ]
    print("\n".join(lines))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("## Container smoke\n\n" + "".join(f"- {line}\n" for line in lines))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="retailinsight-api:smoke")
    parser.add_argument("--workdir", default="/app")
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--no-build", action="store_true", help="check an existing image")
    args = parser.parse_args()
    if not engine_ready():
        return 2
    if not args.no_build:
        print("Building image ...")
        if subprocess.run(["docker", "build", "-t", args.image, "."], check=False).returncode:
            return 1
    problems = content_problems(args.image, args.workdir)
    problems += secret_problems(args.image)
    problems += runtime_problems(args.image)
    isolated, facts = isolated_run(args.image, args.timeout)
    problems += isolated
    problems += published_port_problems(args.image, args.port, args.timeout)
    report(args.image, facts)
    for problem in problems:
        print("FAIL", problem)
    print("container smoke: passed" if not problems else f"container smoke: {len(problems)} failed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
