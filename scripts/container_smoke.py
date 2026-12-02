"""Build the production container image and check it before it ships.

Usage: uv run python scripts/container_smoke.py [--image NAME] [--workdir /app] [--port 18080]

Checks that (1) no development material (.claude/, CLAUDE.md, tests/, docs/, eval/, db/, e2e/,
.github/, .env) is inside the image, (2) the image does not run as root, and (3) the container
starts and GET /health returns 200. It uses dummy, non-secret settings: the app must start
without real credentials because it connects to external services lazily. Needs Docker (start
Docker Desktop first on Windows and macOS). Works the same in CI on Linux.
"""

import argparse
import subprocess
import sys
import time
import urllib.request

DUMMY_ENV = {
    "APP_ENV": "smoke",
    "PORT": "8080",
    "CORS_ORIGINS": "http://localhost:8080",
    "SUPABASE_URL": "https://smoke.supabase.co",
    "SUPABASE_SECRET_KEY": "smoke-not-a-key",
    "DATABASE_URL": "postgresql://smoke:smoke@localhost:5432/smoke",
    "ANTHROPIC_API_KEY": "smoke-not-a-key",
}
MUST_NOT_SHIP = [
    ".claude",
    ".mcp.json",
    "CLAUDE.md",
    "tests",
    "docs",
    "eval",
    "db",
    "e2e",
    ".github",
    ".env",
]


def docker(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


def engine_ready() -> bool:
    try:
        if docker("info").returncode != 0:
            print(
                "Docker is installed but its engine is not running. Start Docker Desktop and retry."
            )
            return False
    except FileNotFoundError:
        print("Docker is not installed or not on PATH.")
        return False
    return True


def image_problems(image: str, workdir: str) -> list[str]:
    names = " ".join(MUST_NOT_SHIP)
    probe = docker(
        "run",
        "--rm",
        "--entrypoint",
        "sh",
        "-w",
        workdir,
        image,
        "-c",
        f'for p in {names}; do [ -e "$p" ] && echo "$p"; done; true',
    )
    problems = [f"development material in image: {p}" for p in probe.stdout.split()]
    user = docker("inspect", "--format", "{{.Config.User}}", image).stdout.strip()
    if user in ("", "0", "root"):
        problems.append("image runs as root (set a non-root USER in the Dockerfile)")
    return problems


def health_ok(image: str, port: int, timeout: int) -> bool:
    env_args = [part for key, value in DUMMY_ENV.items() for part in ("-e", f"{key}={value}")]
    started = docker("run", "-d", "--rm", "-p", f"{port}:8080", *env_args, image)
    if started.returncode != 0:
        print(started.stderr)
        return False
    container = started.stdout.strip()
    healthy = False
    deadline = time.time() + timeout
    try:
        while time.time() < deadline and not healthy:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
                    healthy = resp.status == 200
            except OSError:
                time.sleep(2)
        if not healthy:
            print("Container did not answer /health in time. Last log lines:")
            print(docker("logs", "--tail", "40", container).stdout)
    finally:
        docker("stop", container)
    return healthy


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="retailinsight-api:smoke")
    parser.add_argument("--workdir", default="/app")
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    if not engine_ready():
        return 2
    print("Building image ...")
    if subprocess.run(["docker", "build", "-t", args.image, "."]).returncode != 0:
        return 1
    problems = image_problems(args.image, args.workdir)
    for problem in problems:
        print("FAIL", problem)
    healthy = health_ok(args.image, args.port, args.timeout)
    print("health: 200 OK" if healthy else "FAIL health check")
    return 0 if healthy and not problems else 1


if __name__ == "__main__":
    sys.exit(main())
