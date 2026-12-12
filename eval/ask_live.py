"""Live end-to-end check of the question routes: real Claude calls. Costs money (owner only).

Usage (the owner runs it; Claude Code never does):
    1. In one terminal: uv run uvicorn app.main:app --port 8000   (.env for the dev project)
    2. In another:      uv run python eval/ask_live.py --live [--api http://127.0.0.1:8000]

It refuses to run unless --live is the first argument. Before creating anything it checks:
the API address is localhost; SUPABASE_URL is the development project (DEV_PROJECT_REF);
SUPABASE_PUBLISHABLE_KEY is set and is a publishable key (sb_publishable_...), so a secret
key can never be used to sign in; SUPABASE_SECRET_KEY is set; the demo CSV exists; the local
server answers /health. Then:

1. creates a temporary registered user with the Supabase admin API (a random example.com
   address and a random password, kept in memory only, already confirmed) and signs in with
   the publishable key; the secret key is used only for the admin calls;
2. uploads sample-data/demo_retail_clean.csv through POST /api/datasets on the local server;
3. starts a conversation, asks S01 and checks the answer shows $185,445.03 (paid: 2 calls);
4. repeats the same client_message_id: the same answer, no Claude call and no new count;
5. streams one new question and prints its stage names and the result kind (paid);
6. always cleans up, also after an error or Ctrl+C: deletes the dataset through the API
   (which removes its files), then the user this run created, and nothing else. If clean-up
   fails it prints the user id and dataset id so the owner can remove them.

It prints kinds, headlines, ids, timings and error codes only: never a key, token, password
or email address. A guest asking about the demo is checked after step 7.1 seeds the demo;
until then the db-marked tests cover it. Expected cost on claude-opus-5-5: about US$0.02 per
question with a warm prompt cache, up to about US$0.06 for the first; under US$0.10 in all.
"""

from __future__ import annotations

import json
import secrets
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
DEMO_CSV = ROOT / "sample-data" / "demo_retail_clean.csv"
DEV_PROJECT_REF = "dyrbtcuxbcrwyreuhrih"  # the development project (supabase-dev MCP)
DEFAULT_API = "http://127.0.0.1:8000"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
QUESTION_ID = "S01"
QUESTION = "What were total sales last month?"  # eval/questions.yaml, S01
EXPECTED = "$185,445.03"  # S01 on the demo data (build log 2026-12-12)
STREAM_QUESTION = "Which category had the highest sales last month?"
PUBLISHABLE_PREFIX = "sb_publishable_"
SECRET_PREFIX = "sb_secret_"  # noqa: S105 - a key prefix, not a key
HTTP_TIMEOUT_S = 30.0
QUESTION_TIMEOUT_S = 130.0  # the server answers within QUESTION_WAIT_S (110 s)

Out = Callable[[str], None]


class LiveSettings(BaseSettings):
    """Only what this script needs, read from the environment and .env."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )

    supabase_url: str | None = None
    supabase_secret_key: SecretStr | None = None
    supabase_publishable_key: SecretStr | None = None


class CheckError(Exception):
    """A precondition failed: nothing has been created."""


class StepError(Exception):
    """A step failed after something may have been created (clean-up still runs)."""


@dataclass(frozen=True)
class Checked:
    supabase_url: str
    secret_key: str
    publishable_key: str
    api: str
    csv: bytes


def check(settings: LiveSettings, api: str, csv_path: Path) -> Checked:
    """Every precondition, before any network call that creates something."""
    missing = [
        name
        for name, value in (
            ("SUPABASE_URL", settings.supabase_url),
            ("SUPABASE_SECRET_KEY", settings.supabase_secret_key),
            ("SUPABASE_PUBLISHABLE_KEY", settings.supabase_publishable_key),
        )
        if not value
    ]
    if missing:
        raise CheckError(f"Set {', '.join(missing)} in .env first (see .env.example).")
    assert settings.supabase_url is not None  # noqa: S101 - checked above
    assert settings.supabase_secret_key is not None  # noqa: S101
    assert settings.supabase_publishable_key is not None  # noqa: S101
    publishable = settings.supabase_publishable_key.get_secret_value()
    if not publishable.startswith(PUBLISHABLE_PREFIX):
        raise CheckError(
            "SUPABASE_PUBLISHABLE_KEY is not a publishable key (sb_publishable_...); "
            "never put a secret key there."
        )
    url = settings.supabase_url.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != f"{DEV_PROJECT_REF}.supabase.co":
        raise CheckError("SUPABASE_URL is not the development project; refusing to run.")
    api_parts = urlsplit(api)
    if api_parts.scheme != "http" or api_parts.hostname not in LOCAL_HOSTS:
        raise CheckError("The API address must be a local server (http://127.0.0.1:PORT).")
    if not csv_path.is_file():
        raise CheckError(f"{csv_path.name} is missing: run scripts/generate_data.py first.")
    return Checked(
        supabase_url=url,
        secret_key=settings.supabase_secret_key.get_secret_value(),
        publishable_key=publishable,
        api=api.rstrip("/"),
        csv=csv_path.read_bytes(),
    )


def _admin_headers(secret: str) -> dict[str, str]:
    # New secret keys go in the apikey header only (as app/storage/client.py does).
    headers = {"apikey": secret}
    if not secret.startswith(SECRET_PREFIX):
        headers["Authorization"] = f"Bearer {secret}"
    return headers


def _fail(step: str, response: httpx.Response) -> StepError:
    """One line: the step, the status and an error code; never the body text."""
    code = "?"
    try:
        body = response.json()
        error = body.get("error")
        code = str(error.get("code") if isinstance(error, dict) else body.get("error_code") or "?")[
            :60
        ]
    except (ValueError, AttributeError):
        pass
    return StepError(f"{step} failed: HTTP {response.status_code} ({code})")


def _field(response: httpx.Response, name: str, step: str) -> str:
    """A field of a JSON reply, or a StepError (clean-up still runs; security review L6)."""
    try:
        value = response.json().get(name)
    except (ValueError, AttributeError):
        value = None
    if not isinstance(value, str) or not value:
        raise StepError(f"{step}: the reply had no {name}")
    return value


class Run:
    """One live run and everything it created."""

    def __init__(self, checked: Checked, http: httpx.Client, out: Out) -> None:
        self.c = checked
        self.http = http
        self.out = out
        self.user_id: str | None = None
        self.dataset_id: str | None = None
        self.token: str | None = None

    # ----- Supabase -----

    def create_user(self) -> None:
        email = f"ask-live-{uuid.uuid4().hex}@example.com"
        password = secrets.token_urlsafe(24)
        response = self.http.post(
            f"{self.c.supabase_url}/auth/v1/admin/users",
            headers=_admin_headers(self.c.secret_key),
            json={"email": email, "password": password, "email_confirm": True},
        )
        if response.status_code not in (200, 201):
            raise _fail("Creating the temporary user", response)
        try:
            self.user_id = _field(response, "id", "Creating the temporary user")
        except StepError:
            self.out(
                "A user may have been created without an id in the reply: look for an "
                "ask-live-... address under Authentication, Users on the dev project."
            )
            raise
        self.out(f"Temporary user created: {self.user_id}")
        response = self.http.post(
            f"{self.c.supabase_url}/auth/v1/token",
            params={"grant_type": "password"},
            headers={"apikey": self.c.publishable_key},
            json={"email": email, "password": password},
        )
        if response.status_code != 200:
            raise _fail("Signing in", response)
        self.token = _field(response, "access_token", "Signing in")

    def delete_user(self) -> None:
        if self.user_id is None:
            return
        response = self.http.delete(
            f"{self.c.supabase_url}/auth/v1/admin/users/{self.user_id}",
            headers=_admin_headers(self.c.secret_key),
        )
        if response.status_code not in (200, 204):
            raise _fail("Deleting the temporary user", response)
        self.out("Temporary user deleted.")
        self.user_id = None

    # ----- the API -----

    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def upload(self) -> None:
        response = self.http.post(
            f"{self.c.api}/api/datasets",
            headers=self._auth(),
            files={"file": (DEMO_CSV.name, self.c.csv, "text/csv")},
            timeout=60,
        )
        if response.status_code != 201:
            raise _fail("Uploading the demo CSV", response)
        self.dataset_id = _field(response, "dataset_id", "Uploading the demo CSV")
        self.out(f"Dataset uploaded: {self.dataset_id}")

    def delete_dataset(self) -> None:
        if self.dataset_id is None:
            return
        response = self.http.delete(
            f"{self.c.api}/api/datasets/{self.dataset_id}", headers=self._auth()
        )
        if response.status_code not in (200, 204):
            raise _fail("Deleting the dataset", response)
        self.out("Dataset deleted (with its files).")
        self.dataset_id = None

    def conversation(self) -> str:
        response = self.http.post(
            f"{self.c.api}/api/conversations",
            headers=self._auth(),
            json={"dataset_id": self.dataset_id, "title": "ask_live"},
        )
        if response.status_code != 201:
            raise _fail("Starting a conversation", response)
        return str(response.json()["id"])

    def questions_used(self) -> int:
        response = self.http.get(f"{self.c.api}/api/me", headers=self._auth())
        if response.status_code != 200:
            raise _fail("Reading /api/me", response)
        return int(response.json()["questions_used"])

    def ask(self, conversation_id: str, content: str, cmid: str) -> dict[str, Any]:
        started = time.monotonic()
        response = self.http.post(
            f"{self.c.api}/api/conversations/{conversation_id}/messages",
            headers=self._auth(),
            json={"content": content, "client_message_id": cmid},
            timeout=QUESTION_TIMEOUT_S,
        )
        if response.status_code != 200:
            raise _fail("Asking", response)
        body: dict[str, Any] = response.json()
        self.out(f"  answered in {time.monotonic() - started:.1f} s")
        return body

    def stream(self, conversation_id: str, content: str) -> dict[str, Any]:
        last: dict[str, Any] = {}
        stages: list[str] = []
        heartbeats = 0
        with self.http.stream(
            "POST",
            f"{self.c.api}/api/conversations/{conversation_id}/messages/stream",
            headers=self._auth(),
            json={"content": content, "client_message_id": str(uuid.uuid4())},
            timeout=QUESTION_TIMEOUT_S,
        ) as response:
            if response.status_code != 200:
                response.read()
                raise _fail("Streaming", response)
            for line in response.iter_lines():
                if line.startswith(":"):
                    heartbeats += 1
                elif line.startswith("data: "):
                    event = json.loads(line[6:])
                    if event.get("event") == "stage":
                        stages.append(str(event.get("stage")))
                    else:
                        last = event
        self.out(f"  stages: {', '.join(stages)}; heartbeats: {heartbeats}")
        return last


def _describe(body: dict[str, Any]) -> str:
    kind = body.get("kind")
    if kind == "answer":
        answer = body.get("answer") or {}
        return (
            f"answer ({body.get('explanation_source')}): {answer.get('headline')!r}; "
            f"run {body.get('analysis_run_id')}"
        )
    if kind == "clarification":
        return f"clarification: {(body.get('clarification') or {}).get('question')!r}"
    return f"unsupported: {(body.get('unsupported') or {}).get('reason')!r}"


def _steps(run: Run) -> int:
    out = run.out
    run.create_user()
    run.upload()
    conversation_id = run.conversation()
    cmid = str(uuid.uuid4())
    out(f"{QUESTION_ID}: {QUESTION}")
    first = run.ask(conversation_id, QUESTION, cmid)
    out(f"  {_describe(first)}")
    shown = json.dumps(first.get("result") or {}) + json.dumps(first.get("answer") or {})
    ok = first.get("kind") == "answer" and EXPECTED in shown
    out(f"  shows {EXPECTED}: {'yes' if ok else 'NO'}")
    before = run.questions_used()
    again = run.ask(conversation_id, QUESTION, cmid)
    after = run.questions_used()
    same = again == first
    out(f"Repeat of the same client_message_id: identical {same}; count {before} -> {after}")
    ok = ok and same and before == after
    out(f"Stream: {STREAM_QUESTION}")
    final = run.stream(conversation_id, STREAM_QUESTION)
    if final.get("event") == "result":
        out(f"  {_describe(final['data'])}")
    else:
        error = final.get("error") or {}
        out(f"  error event: {error.get('code')}")
        ok = False
    out("PASSED" if ok else "FAILED")
    return 0 if ok else 1


@contextmanager
def _cleaned(run: Run) -> Iterator[None]:
    try:
        yield
    finally:
        for step in (run.delete_dataset, run.delete_user):
            try:
                step()
            except (StepError, httpx.HTTPError, KeyboardInterrupt) as exc:
                # Ctrl+C during clean-up skips only this step; the ids are still printed.
                reason = str(exc) if isinstance(exc, StepError) else type(exc).__name__
                run.out(f"Clean-up step failed: {reason}")
        if run.dataset_id or run.user_id:
            run.out(
                "Remove these by hand on the dev project: "
                f"dataset {run.dataset_id or '-'}, user {run.user_id or '-'}"
            )


def _print(text: str) -> None:
    sys.stdout.write(text + chr(10))


def _api(argv: list[str]) -> str | None:
    """The API address from the arguments (after --live), or None if they are wrong."""
    if len(argv) == 1:
        return DEFAULT_API
    if len(argv) == 3 and argv[1] == "--api":
        return argv[2]
    return None


def _server_up(http: httpx.Client, api: str, write: Out) -> bool:
    try:
        health = http.get(f"{api}/health")
    except httpx.HTTPError as exc:
        write(f"The local server does not answer ({type(exc).__name__}); start it first.")
        return False
    if health.status_code != 200:
        write("The local server does not answer /health; start it first.")
        return False
    return True


def _live(checked: Checked, http: httpx.Client, write: Out) -> int:
    run = Run(checked, http, write)
    try:
        with _cleaned(run):
            return _steps(run)
    except StepError as exc:
        write(str(exc))
    except httpx.HTTPError as exc:
        write(f"Network error: {type(exc).__name__}")
    except KeyboardInterrupt:
        write("Interrupted; cleaned up.")
        return 130
    return 1


def main(
    argv: list[str],
    *,
    settings: LiveSettings | None = None,
    transport: httpx.BaseTransport | None = None,
    out: Out | None = None,
    csv_path: Path = DEMO_CSV,
) -> int:
    write: Out = out or _print
    if not argv or argv[0] != "--live":
        write("This makes real Claude API calls (costs money). Run with --live first.")
        return 2
    api = _api(argv)
    if api is None:
        write("Usage: ask_live.py --live [--api http://127.0.0.1:PORT]")
        return 2
    try:
        checked = check(settings or LiveSettings(), api, csv_path)
    except CheckError as exc:
        write(str(exc))
        return 2
    with httpx.Client(transport=transport, timeout=HTTP_TIMEOUT_S) as http:
        if not _server_up(http, checked.api, write):
            return 2
        return _live(checked, http, write)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
