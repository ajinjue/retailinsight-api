"""eval/ask_live.py without the network: its guards, its steps, clean-up and what it prints.

Supabase Auth and the local API are answered by httpx.MockTransport; nothing is paid.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from eval import ask_live
from eval.ask_live import EXPECTED, LiveSettings, main

DEV_URL = f"https://{ask_live.DEV_PROJECT_REF}.supabase.co"
SECRET = "sb_secret_TESTSECRETVALUE"
PUBLISHABLE = "sb_publishable_TESTPUBLISHABLE"
TOKEN = "eyJ.TEST-ACCESS-TOKEN.sig"


def settings(**overrides: Any) -> LiveSettings:
    values: dict[str, Any] = {
        "supabase_url": DEV_URL,
        "supabase_secret_key": SecretStr(SECRET),
        "supabase_publishable_key": SecretStr(PUBLISHABLE),
    }
    values.update(overrides)
    return LiveSettings(_env_file=None, **values)


def no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected request to {request.url.host}")


class Fake:
    """The dev project's Auth API and the local server."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.sent: list[Any] = []
        self.user_id = str(uuid.uuid4())
        self.dataset_id = str(uuid.uuid4())
        self.fail: dict[tuple[str, str], int] = {}
        self.interrupt_on: tuple[str, str] | None = None
        answer = {
            "schema_version": 1,
            "kind": "answer",
            "answer": {"headline": f"Total sales last month were {EXPECTED}."},
            "result": {"display": {"values": {"value": EXPECTED}}},
            "explanation_source": "ai",
            "analysis_run_id": str(uuid.uuid4()),
        }
        self.answer = answer

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        key = (request.method, self._route(path))
        self.calls.append(key)
        if request.content and request.headers.get("content-type", "").startswith(
            "application/json"
        ):
            self.sent.append(json.loads(request.content))
        if key == self.interrupt_on:
            raise KeyboardInterrupt
        if key in self.fail:
            return httpx.Response(self.fail[key], json={"error": {"code": "llm_unavailable"}})
        return self._answer(key)

    @staticmethod
    def _route(path: str) -> str:
        if path.startswith("/auth/v1/admin/users/"):
            return "/auth/v1/admin/users/{id}"
        if path.startswith("/api/datasets/"):
            return "/api/datasets/{id}"
        if path.endswith("/messages/stream"):
            return "stream"
        if path.endswith("/messages"):
            return "messages"
        return path

    def _answer(self, key: tuple[str, str]) -> httpx.Response:
        stream = (
            'event: stage\ndata: {"event":"stage","stage":"understanding"}\n\n'
            ": heartbeat\n\n"
            'event: result\ndata: {"event":"result","data":{"kind":"clarification",'
            '"clarification":{"question":"Which period?"}}}\n\n'
        )
        answers: dict[tuple[str, str], httpx.Response] = {
            ("GET", "/health"): httpx.Response(200, json={"status": "ok"}),
            ("POST", "/auth/v1/admin/users"): httpx.Response(200, json={"id": self.user_id}),
            ("POST", "/auth/v1/token"): httpx.Response(200, json={"access_token": TOKEN}),
            ("POST", "/api/datasets"): httpx.Response(201, json={"dataset_id": self.dataset_id}),
            ("POST", "/api/conversations"): httpx.Response(201, json={"id": str(uuid.uuid4())}),
            ("POST", "messages"): httpx.Response(200, json=self.answer),
            ("GET", "/api/me"): httpx.Response(200, json={"questions_used": 1}),
            ("POST", "stream"): httpx.Response(
                200, content=stream.encode(), headers={"content-type": "text/event-stream"}
            ),
            ("DELETE", "/api/datasets/{id}"): httpx.Response(204),
            ("DELETE", "/auth/v1/admin/users/{id}"): httpx.Response(200, json={}),
        }
        return answers[key]


def run(fake: Fake | None = None, argv: list[str] | None = None, **kwargs: Any) -> tuple[int, str]:
    lines: list[str] = []
    transport = httpx.MockTransport(fake.handle if fake else no_network)
    code = main(
        argv if argv is not None else ["--live"],
        settings=kwargs.pop("live_settings", settings()),
        transport=transport,
        out=lines.append,
        **kwargs,
    )
    return code, "\n".join(lines)


def assert_nothing_secret(output: str, fake: Fake) -> None:
    for secret in (SECRET, PUBLISHABLE, TOKEN):
        assert secret not in output
    created = next(s for s in fake.sent if isinstance(s, dict) and "password" in s)
    assert created["password"] not in output and created["email"] not in output
    assert "@example.com" not in output


# ----- guards: nothing is created -----


@pytest.mark.parametrize("argv", [[], ["--dry"], ["x", "--live"]])
def test_it_refuses_without_live_first(argv: list[str]) -> None:
    code, output = run(argv=argv)
    assert code == 2 and "--live" in output


@pytest.mark.parametrize(
    ("overrides", "names"),
    [
        ({"supabase_publishable_key": None}, "SUPABASE_PUBLISHABLE_KEY"),
        ({"supabase_secret_key": None}, "SUPABASE_SECRET_KEY"),
        ({"supabase_url": None}, "SUPABASE_URL"),
    ],
)
def test_a_missing_setting_is_named_before_anything_happens(
    overrides: dict[str, Any], names: str
) -> None:
    code, output = run(live_settings=settings(**overrides))
    assert code == 2 and names in output


def test_a_secret_key_is_never_used_as_the_publishable_key() -> None:
    code, output = run(live_settings=settings(supabase_publishable_key=SecretStr(SECRET)))
    assert code == 2 and "not a publishable key" in output and SECRET not in output


@pytest.mark.parametrize(
    "url", ["https://otherprojectref.supabase.co", f"http://{ask_live.DEV_PROJECT_REF}.supabase.co"]
)
def test_only_the_development_project_is_allowed(url: str) -> None:
    code, output = run(live_settings=settings(supabase_url=url))
    assert code == 2 and "development project" in output


@pytest.mark.parametrize("api", ["https://api.example.com", "http://10.0.0.5:8000"])
def test_only_a_local_api_is_allowed(api: str) -> None:
    code, output = run(argv=["--live", "--api", api])
    assert code == 2 and "local server" in output


def test_a_missing_csv_stops_before_anything_is_created(tmp_path: Path) -> None:
    code, output = run(csv_path=tmp_path / "missing.csv")
    assert code == 2 and "generate_data" in output


def test_a_server_that_is_not_running_stops_before_anything_is_created() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    lines: list[str] = []
    code = main(
        ["--live"], settings=settings(), transport=httpx.MockTransport(down), out=lines.append
    )
    assert code == 2 and "start it first" in lines[0]


# ----- the run -----


def test_a_full_run_checks_the_answer_the_replay_and_the_stream_then_cleans_up() -> None:
    fake = Fake()
    code, output = run(fake)
    assert code == 0 and "PASSED" in output
    assert f"shows {EXPECTED}: yes" in output and "identical True; count 1 -> 1" in output
    assert "stages: understanding; heartbeats: 1" in output
    assert fake.calls[-2:] == [
        ("DELETE", "/api/datasets/{id}"),
        ("DELETE", "/auth/v1/admin/users/{id}"),
    ]
    assert fake.calls.count(("DELETE", "/auth/v1/admin/users/{id}")) == 1
    assert_nothing_secret(output, fake)


def test_the_temporary_user_is_confirmed_with_a_random_example_address() -> None:
    fake = Fake()
    run(fake)
    created = next(s for s in fake.sent if isinstance(s, dict) and "password" in s)
    assert created["email_confirm"] is True and created["email"].endswith("@example.com")
    assert len(created["password"]) >= 24


def test_a_wrong_answer_fails_the_run() -> None:
    fake = Fake()
    fake.answer = {**fake.answer, "answer": {"headline": "x"}, "result": {}}
    code, output = run(fake)
    assert code == 1 and "FAILED" in output and f"shows {EXPECTED}: NO" in output


def test_a_failing_step_still_cleans_up() -> None:
    fake = Fake()
    fake.fail[("POST", "messages")] = 503
    code, output = run(fake)
    assert code == 1 and "Asking failed: HTTP 503 (llm_unavailable)" in output
    assert ("DELETE", "/api/datasets/{id}") in fake.calls
    assert ("DELETE", "/auth/v1/admin/users/{id}") in fake.calls
    assert_nothing_secret(output, fake)


def test_ctrl_c_still_cleans_up() -> None:
    fake = Fake()
    fake.interrupt_on = ("POST", "messages")
    code, output = run(fake)
    assert code == 130 and "Interrupted" in output
    assert fake.calls[-2:] == [
        ("DELETE", "/api/datasets/{id}"),
        ("DELETE", "/auth/v1/admin/users/{id}"),
    ]


def test_a_failed_upload_deletes_only_the_user() -> None:
    fake = Fake()
    fake.fail[("POST", "/api/datasets")] = 413
    code, _ = run(fake)
    assert code == 1
    assert ("DELETE", "/api/datasets/{id}") not in fake.calls
    assert ("DELETE", "/auth/v1/admin/users/{id}") in fake.calls


def test_a_failed_clean_up_prints_the_ids_to_remove() -> None:
    fake = Fake()
    fake.fail[("DELETE", "/auth/v1/admin/users/{id}")] = 500
    code, output = run(fake)
    assert "Clean-up step failed" in output
    assert f"user {fake.user_id}" in output and "dataset -" in output
    assert code == 0  # the check itself passed; the leftover is reported


def test_secret_keys_go_only_in_the_apikey_header_of_admin_calls() -> None:
    seen: list[httpx.Request] = []
    fake = Fake()

    def spy(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return fake.handle(request)

    main(["--live"], settings=settings(), transport=httpx.MockTransport(spy), out=lambda _: None)
    for request in seen:
        uses_secret = SECRET in request.headers.get("apikey", "")
        assert uses_secret == request.url.path.startswith("/auth/v1/admin/")
        assert SECRET not in request.headers.get("authorization", "")


def test_a_created_user_without_an_id_is_reported_and_nothing_else_runs() -> None:
    fake = Fake()
    original = fake._answer

    def no_id(key: tuple[str, str]) -> httpx.Response:
        if key == ("POST", "/auth/v1/admin/users"):
            return httpx.Response(200, json={"user": "?"})
        return original(key)

    fake._answer = no_id  # type: ignore[method-assign]
    code, output = run(fake)
    assert code == 1 and "reply had no id" in output and "ask-live-..." in output
    assert ("POST", "/api/datasets") not in fake.calls
    assert "@example.com" not in output and SECRET not in output


def test_ctrl_c_during_clean_up_still_reports_what_is_left() -> None:
    fake = Fake()
    fake.interrupt_on = ("DELETE", "/api/datasets/{id}")
    code, output = run(fake)
    assert "Clean-up step failed: KeyboardInterrupt" in output
    assert ("DELETE", "/auth/v1/admin/users/{id}") in fake.calls  # the next step still ran
    assert f"dataset {fake.dataset_id}" in output
    assert code == 0
