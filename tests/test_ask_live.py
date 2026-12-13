"""eval/ask_live.py without the network: its guards, its steps, clean-up and what it prints.

Supabase Auth and the local API are answered by httpx.MockTransport; nothing is paid. Every
local API reply is built from the API's own response models (app/schemas), so a script that
reads a field the API does not send fails here, not in the owner's live run.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, SecretStr

from app.ingestion.csv_reader import read_csv
from app.presentation.answer import StructuredAnswer
from app.presentation.format import present
from app.profiling import profile_table
from app.schemas.conversations import (
    Clarification,
    ConversationResponse,
    QuestionResponse,
    ResultEvent,
    StageEvent,
)
from app.schemas.datasets import DatasetColumn, DatasetUploadResponse
from app.schemas.errors import ErrorDetail, ErrorResponse
from app.schemas.health import HealthResponse
from app.schemas.me import MeResponse, UsageToday
from eval import ask_live
from eval.ask_live import EXPECTED, LiveSettings, main
from tests.analytics.helpers import call, from_csv
from tests.conftest import make_settings

DEV_URL = f"https://{ask_live.DEV_PROJECT_REF}.supabase.co"
SECRET = "sb_secret_TESTSECRETVALUE"
PUBLISHABLE = "sb_publishable_TESTPUBLISHABLE"
TOKEN = "eyJ.TEST-ACCESS-TOKEN.sig"
CSV = "order_date,sales_amount\n2026-10-05,100.00\n2026-11-02,85.03\n"
NOW = datetime(2026, 12, 13, tzinfo=UTC)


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


def reply(status: int, model: BaseModel) -> httpx.Response:
    """A local API reply exactly as FastAPI would serialise the response model."""
    return httpx.Response(
        status,
        content=model.model_dump_json().encode("utf-8"),
        headers={"content-type": "application/json"},
    )


def sse(*events: BaseModel) -> bytes:
    lines = [": heartbeat\n\n"]
    for event in events:
        name = getattr(event, "event", "message")
        lines.append(f"event: {name}\ndata: {event.model_dump_json()}\n\n")
    return "".join(lines).encode("utf-8")


def upload_response(dataset_id: uuid.UUID) -> DatasetUploadResponse:
    profiled = profile_table(read_csv(CSV.encode("utf-8"), make_settings()))
    columns = [
        DatasetColumn(
            position=i,
            column_name=c.name,
            source_name=c.name,
            inferred_type=c.inferred_type,
            suggested_role=None,
            role_confidence=None,
            needs_confirmation=False,
            confirmed_role=None,
            description=None,
            unit=None,
        )
        for i, c in enumerate(profiled.profile.columns)
    ]
    return DatasetUploadResponse(
        dataset_id=dataset_id,
        version_id=uuid.uuid4(),
        name="demo_retail_clean",
        original_filename="demo_retail_clean.csv",
        file_type="csv",
        status="ready",
        created_at=NOW,
        profile=profiled.profile,
        columns=columns,
    )


def answer_response(conversation_id: uuid.UUID) -> QuestionResponse:
    result = call(
        "aggregate_metric", from_csv(CSV), metric={"column": "sales_amount", "agg": "sum"}
    )
    return QuestionResponse(
        kind="answer",
        conversation_id=conversation_id,
        user_message_id=uuid.uuid4(),
        message_id=uuid.uuid4(),
        analysis_run_id=uuid.uuid4(),
        answer=StructuredAnswer(
            headline=f"Total sales last month were {EXPECTED}.",
            details=["Based on the data."],
            explanation_source="ai",
        ),
        result=present(result, "en-CA", "CAD"),
        explanation_source="ai",
    )


class Fake:
    """The dev project's Auth API and the local server."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.sent: list[Any] = []
        self.user_id = str(uuid.uuid4())
        self.dataset_id = uuid.uuid4()
        self.conversation_id = uuid.uuid4()
        self.fail: dict[tuple[str, str], int] = {}
        self.interrupt_on: tuple[str, str] | None = None
        self.replace: dict[tuple[str, str], httpx.Response] = {}
        self.answer = answer_response(self.conversation_id)
        self.stream_events: list[BaseModel] = [
            StageEvent(stage="understanding"),
            ResultEvent(
                data=QuestionResponse(
                    kind="clarification",
                    conversation_id=self.conversation_id,
                    user_message_id=uuid.uuid4(),
                    message_id=uuid.uuid4(),
                    analysis_run_id=uuid.uuid4(),
                    clarification=Clarification(question="Which period?"),
                )
            ),
        ]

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
            error = ErrorDetail(
                code="llm_unavailable", message="Try again later.", request_id="req_test"
            )
            return reply(self.fail[key], ErrorResponse(error=error))
        if key in self.replace:
            return self.replace[key]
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
        conversation = ConversationResponse(
            id=self.conversation_id, dataset_id=self.dataset_id, title="ask_live", created_at=NOW
        )
        usage = UsageToday(questions_used=1, questions_limit=30, uploads_used=1, uploads_limit=5)
        me = MeResponse(user_id=uuid.UUID(self.user_id), is_anonymous=False, usage=usage)
        stream = httpx.Response(
            200, content=sse(*self.stream_events), headers={"content-type": "text/event-stream"}
        )
        answers: dict[tuple[str, str], httpx.Response] = {
            ("GET", "/health"): reply(200, HealthResponse()),
            # Supabase Auth (not this API's models): only the fields the script reads.
            ("POST", "/auth/v1/admin/users"): httpx.Response(200, json={"id": self.user_id}),
            ("POST", "/auth/v1/token"): httpx.Response(200, json={"access_token": TOKEN}),
            ("DELETE", "/auth/v1/admin/users/{id}"): httpx.Response(200, json={}),
            ("POST", "/api/datasets"): reply(201, upload_response(self.dataset_id)),
            ("POST", "/api/conversations"): reply(201, conversation),
            ("POST", "messages"): reply(200, self.answer),
            ("GET", "/api/me"): reply(200, me),
            ("POST", "stream"): stream,
            ("DELETE", "/api/datasets/{id}"): httpx.Response(204),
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


def assert_cleaned_up(fake: Fake) -> None:
    assert fake.calls[-2:] == [
        ("DELETE", "/api/datasets/{id}"),
        ("DELETE", "/auth/v1/admin/users/{id}"),
    ]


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
    assert "clarification: 'Which period?'" in output
    assert_cleaned_up(fake)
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
    assert fake.answer.answer is not None
    wrong = fake.answer.answer.model_copy(update={"headline": "Sales were steady."})
    fake.answer = fake.answer.model_copy(update={"answer": wrong, "result": None})
    code, output = run(fake)
    assert code == 1 and "FAILED" in output and f"shows {EXPECTED}: NO" in output


def test_a_stream_error_event_fails_the_run() -> None:
    from app.schemas.conversations import ErrorEvent

    fake = Fake()
    error = ErrorDetail(code="llm_busy", message="Busy.", request_id="req_test")
    fake.stream_events = [StageEvent(stage="understanding"), ErrorEvent(error=error)]
    code, output = run(fake)
    assert code == 1 and "error event: llm_busy" in output
    assert_cleaned_up(fake)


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
    assert_cleaned_up(fake)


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
    fake.replace[("POST", "/auth/v1/admin/users")] = httpx.Response(200, json={"user": "?"})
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


# ----- replies of an unexpected shape: one line, and clean-up still runs -----


def _json(status: int, body: Any) -> httpx.Response:
    return httpx.Response(status, json=body)


@pytest.mark.parametrize(
    ("key", "bad", "line"),
    [
        # The shape the script used to expect, which hid the bug (usage.questions_used).
        (
            ("GET", "/api/me"),
            _json(200, {"questions_used": 1}),
            "Reading /api/me: the reply is not a MeResponse: user_id missing",
        ),
        (
            ("POST", "/api/conversations"),
            _json(201, {"conversation_id": "x"}),
            "Starting a conversation: the reply is not a ConversationResponse: id missing",
        ),
        (
            ("POST", "messages"),
            httpx.Response(200, content=b"<html>proxy error</html>"),
            "Asking: the reply is not a QuestionResponse: (the whole reply) json_invalid",
        ),
        (
            ("POST", "messages"),
            _json(200, {"kind": "answer"}),
            "Asking: the reply is not a QuestionResponse: conversation_id missing",
        ),
        (
            ("POST", "stream"),
            httpx.Response(200, content=b'data: {"event": "progress"}\n\n'),
            "Streaming: the reply is not a stream event:",
        ),
    ],
    ids=["me-old-shape", "conversation", "not-json", "answer-missing-fields", "stream-event"],
)
def test_an_unexpected_reply_shape_is_one_line_and_cleans_up(
    key: tuple[str, str], bad: httpx.Response, line: str
) -> None:
    fake = Fake()
    fake.replace[key] = bad
    code, output = run(fake)
    assert code == 1
    [reported] = [o for o in output.splitlines() if "the reply is not a" in o]
    assert reported.startswith(line)
    assert "Traceback" not in output and "proxy error" not in output
    assert_cleaned_up(fake)
    assert_nothing_secret(output, fake)


def test_an_upload_reply_of_the_wrong_shape_still_deletes_the_dataset() -> None:
    fake = Fake()
    body = {"dataset_id": str(fake.dataset_id), "status": "processing"}
    fake.replace[("POST", "/api/datasets")] = _json(201, body)
    code, output = run(fake)
    assert (
        code == 1 and "Uploading the demo CSV: the reply is not a DatasetUploadResponse" in output
    )
    assert_cleaned_up(fake)
    assert "Remove these by hand" not in output


def test_a_stream_without_a_result_fails_the_run() -> None:
    fake = Fake()
    fake.stream_events = [StageEvent(stage="understanding")]
    code, output = run(fake)
    assert code == 1 and "without a result or error event" in output
    assert_cleaned_up(fake)


MARKER = "MARKER-FROM-THE-REPLY"


def test_an_upload_reply_with_an_id_that_is_not_a_uuid_is_never_used_or_printed() -> None:
    fake = Fake()
    body = {"dataset_id": f"../me/{MARKER}", "status": "processing"}
    fake.replace[("POST", "/api/datasets")] = _json(201, body)
    code, output = run(fake)
    assert code == 1 and MARKER not in output and "may have been created" in output
    assert ("DELETE", "/api/datasets/{id}") not in fake.calls
    assert fake.calls[-1] == ("DELETE", "/auth/v1/admin/users/{id}")


def test_a_created_user_id_that_is_not_a_uuid_is_never_used_or_printed() -> None:
    fake = Fake()
    fake.replace[("POST", "/auth/v1/admin/users")] = _json(200, {"id": f"../{MARKER}"})
    code, output = run(fake)
    assert code == 1 and MARKER not in output and "ask-live-..." in output
    assert not any(method == "DELETE" for method, _ in fake.calls)


def test_dictionary_keys_from_the_reply_never_reach_the_output() -> None:
    fake = Fake()
    body = fake.answer.model_dump(mode="json")
    body["result"]["display"]["values"] = {MARKER: 5}  # a data key with a wrong value type
    fake.replace[("POST", "messages")] = _json(200, body)
    code, output = run(fake)
    assert code == 1 and MARKER not in output
    assert "result.display.values.<key> string_type" in output
    assert_cleaned_up(fake)
