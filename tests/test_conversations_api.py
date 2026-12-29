"""Conversation and question routes through TestClient (fake Claude, Storage and database).

The question flow itself is covered in tests/ai/test_orchestrator.py; these tests cover what
the routes add: ownership and claim errors before any work, the saved-answer replay, the
JSON wait limit, the stream's events, headers, heartbeats and wait limit, slots, guests,
body caps and the shutdown hook.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

import app.ai.client
import app.ai.explain
import app.db.pool
from app.questions.runner import QuestionRunner
from app.storage import StorageClient
from tests.ai.fakes import FakeApi, json_response, message, text, thinking, tool_use
from tests.conftest import FakeJwksEndpoint, TokenFactory, assert_error_shape, make_settings
from tests.fakes import FakeDatasetDb, FakeStorage
from tests.questions.helpers import message_rows
from tests.test_analyze_api import TOTAL_SALES, analyze
from tests.test_datasets_api import Api

SUM = {"metric": "sales_amount", "agg": "sum"}
QUESTION = "What were total sales?"


def routed(arguments: dict[str, Any] = SUM, name: str = "aggregate_metric") -> httpx2.Response:
    return json_response(message([thinking(), tool_use(name, arguments)], stop_reason="tool_use"))


def draft(headline: str) -> httpx2.Response:
    body = {"headline": headline, "details": ["Based on the data."], "caveats": []}
    return json_response(message([thinking(), text(json.dumps(body))]))


@dataclass
class Qa:
    api: Api
    claude: FakeApi
    dataset_id: uuid.UUID
    closed: bool = False

    @property
    def client(self) -> TestClient:
        return self.api.client

    @property
    def db(self) -> FakeDatasetDb:
        return self.api.db

    @property
    def runner(self) -> QuestionRunner:
        runner: QuestionRunner = self.client.app.state.question_runner  # type: ignore[attr-defined]
        return runner

    def total(self) -> str:
        value: str = analyze(self.api, self.dataset_id, TOTAL_SALES).json()["display"]["values"][
            "value"
        ]
        return value

    def good_draft(self) -> httpx2.Response:
        return draft(f"Total sales were {self.total()}.")

    def conversation(
        self,
        user: uuid.UUID | None = None,
        *,
        guest: bool = False,
        dataset: uuid.UUID | None = None,
    ) -> uuid.UUID:
        response = self.client.post(
            "/api/conversations",
            json={"dataset_id": str(dataset or self.dataset_id)},
            headers=self.api.auth(user or self.api.owner, guest=guest),
        )
        assert response.status_code == 201, response.text
        return uuid.UUID(response.json()["id"])

    def ask(
        self,
        conversation_id: uuid.UUID,
        content: str = QUESTION,
        cmid: uuid.UUID | None = None,
        *,
        user: uuid.UUID | None = None,
        guest: bool = False,
        stream: bool = False,
    ) -> Any:
        path = f"/api/conversations/{conversation_id}/messages" + ("/stream" if stream else "")
        return self.client.post(
            path,
            json={"content": content, "client_message_id": str(cmid or uuid.uuid4())},
            headers=self.api.auth(user or self.api.owner, guest=guest),
        )

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.client.__exit__(None, None, None)

    def wait_idle(self, timeout_s: float = 10) -> None:
        end = time.monotonic() + timeout_s
        while self.runner.running and time.monotonic() < end:
            time.sleep(0.01)
        assert self.runner.running == 0


def events(body: str) -> list[tuple[str, Any]]:
    """(event name, data) for each event; heartbeat comments as ("heartbeat", None)."""
    out: list[tuple[str, Any]] = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        if block.startswith(":"):
            out.append(("heartbeat", None))
            continue
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


QaFactory = Callable[..., Qa]


@pytest.fixture
def build_qa(
    monkeypatch: pytest.MonkeyPatch, jwks_endpoint: FakeJwksEndpoint, make_token: TokenFactory
) -> Iterator[QaFactory]:
    built: list[Qa] = []

    def _build(responses: list[Any] | None = None, **overrides: Any) -> Qa:
        from app.factory import create_app

        db = FakeDatasetDb()
        monkeypatch.setattr(app.db.pool, "ConnectionPool", db)
        settings = make_settings(**overrides)
        application = create_app(settings)
        storage = FakeStorage()
        application.state.storage = StorageClient(settings, transport=storage.transport())
        claude = FakeApi(list(responses or []))
        application.state.claude_client = claude.client(settings)
        client = TestClient(application, raise_server_exceptions=False)
        client.__enter__()
        api = Api(client, storage, db, make_token, uuid.uuid4(), uuid.uuid4())
        qa = Qa(api, claude, uuid.uuid4())
        built.append(qa)
        qa.dataset_id = api.uploaded()
        return qa

    yield _build
    for qa in built:
        qa.close()


@pytest.fixture
def qa(build_qa: QaFactory) -> Qa:
    return build_qa()


@pytest.fixture
def short_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let Claude calls start with little time left (for second-scale deadlines in tests)."""
    monkeypatch.setattr(app.ai.client, "MIN_ATTEMPT_S", 0.01)
    monkeypatch.setattr(app.ai.explain, "MIN_EXPLAIN_S", 0.01)


def blocked(release: threading.Event, response: Any) -> Callable[[Any], Any]:
    def answer(_: Any) -> Any:
        release.wait(10)
        return response

    return answer


# ----- POST /api/conversations -----


def test_a_conversation_starts_on_the_users_own_dataset(qa: Qa) -> None:
    response = qa.client.post(
        "/api/conversations",
        json={"dataset_id": str(qa.dataset_id), "title": "  Q4 review  "},
        headers=qa.api.auth(qa.api.owner),
    )
    assert response.status_code == 201
    body = response.json()
    assert body["dataset_id"] == str(qa.dataset_id) and body["title"] == "Q4 review"
    assert uuid.UUID(body["id"]) in qa.db.state.conversations


@pytest.mark.parametrize("guest", [True, False])
def test_another_users_dataset_is_404_but_the_demo_is_open_to_guests(qa: Qa, guest: bool) -> None:
    visitor = uuid.uuid4()
    response = qa.client.post(
        "/api/conversations",
        json={"dataset_id": str(qa.dataset_id)},
        headers=qa.api.auth(visitor, guest=guest),
    )
    assert_error_shape(response, 404, "not_found")
    qa.db.mark_demo(qa.dataset_id)
    assert qa.conversation(visitor, guest=guest) is not None


def test_a_missing_dataset_and_a_bad_body_are_refused(qa: Qa) -> None:
    missing = qa.client.post(
        "/api/conversations",
        json={"dataset_id": str(uuid.uuid4())},
        headers=qa.api.auth(qa.api.owner),
    )
    assert_error_shape(missing, 404, "not_found")
    bad = qa.client.post(
        "/api/conversations", json={"dataset_id": "x"}, headers=qa.api.auth(qa.api.owner)
    )
    assert_error_shape(bad, 422, "invalid_parameters")
    unauthenticated = qa.client.post("/api/conversations", json={"dataset_id": str(qa.dataset_id)})
    assert_error_shape(unauthenticated, 401, "unauthorized")


@pytest.mark.parametrize("path", ["/api/conversations", "/api/conversations/x/messages/stream"])
def test_oversized_bodies_are_413_before_parsing(qa: Qa, path: str) -> None:
    response = qa.client.post(
        path,
        content=b'{"content": "' + b"a" * 20_000 + b'"}',
        headers={**qa.api.auth(qa.api.owner), "Content-Type": "application/json"},
    )
    assert_error_shape(response, 413, "file_too_large")


def test_an_oversized_rename_is_413_and_one_without_a_token_401_before_parsing(qa: Qa) -> None:
    path = f"/api/conversations/{uuid.uuid4()}"
    body = b'{"title": "' + b"a" * 20_000 + b'"}'
    json_type = {"Content-Type": "application/json"}
    large = qa.client.patch(path, content=body, headers={**qa.api.auth(qa.api.owner), **json_type})
    assert_error_shape(large, 413, "file_too_large")
    anonymous = qa.client.patch(path, content=body, headers=json_type)
    assert_error_shape(anonymous, 401, "unauthorized")


# ----- POST /api/conversations/{id}/messages -----


def test_a_question_is_answered_and_a_repeat_returns_the_saved_answer(build_qa: QaFactory) -> None:
    qa = build_qa()
    qa.claude.responses += [routed(), qa.good_draft()]
    cid, cmid = qa.conversation(), uuid.uuid4()
    first = qa.ask(cid, cmid=cmid)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["kind"] == "answer" and body["schema_version"] == 1
    assert body["result"]["display"]["kpi"]["value"] == qa.total()
    calls, counted = len(qa.claude.requests), qa.db.state.usage[qa.api.owner][0]
    again = qa.ask(cid, cmid=cmid)
    assert again.status_code == 200 and again.json() == body
    assert len(qa.claude.requests) == calls  # no Claude call
    assert qa.db.state.usage[qa.api.owner][0] == counted == 1  # no new count


def test_a_reused_id_with_other_text_is_422(qa: Qa) -> None:
    qa.claude.responses.append(routed({"question": "Which period?"}, "ask_clarification"))
    cid, cmid = qa.conversation(), uuid.uuid4()
    assert qa.ask(cid, cmid=cmid).status_code == 200
    response = qa.ask(cid, "Something else?", cmid)
    assert_error_shape(response, 422, "invalid_parameters")


def test_another_users_conversation_is_404_and_nothing_is_saved(qa: Qa) -> None:
    cid = qa.conversation()
    response = qa.ask(cid, user=qa.api.stranger)
    assert_error_shape(response, 404, "not_found")
    assert qa.db.state.messages == [] and qa.claude.requests == []


def test_an_unknown_conversation_is_404(qa: Qa) -> None:
    assert_error_shape(qa.ask(uuid.uuid4()), 404, "not_found")


@pytest.mark.parametrize(("guest", "cap"), [(True, 15), (False, 30)])
def test_the_daily_cap_is_429_with_nothing_saved_or_called(qa: Qa, guest: bool, cap: int) -> None:
    qa.db.mark_demo(qa.dataset_id)
    visitor = uuid.uuid4()
    cid = qa.conversation(visitor, guest=guest)
    qa.db.state.usage[visitor] = (cap, 0)
    response = qa.ask(cid, user=visitor, guest=guest)
    assert_error_shape(response, 429, "daily_limit")
    assert qa.db.state.messages == [] and qa.claude.requests == []


def test_the_global_cap_is_429_global_limit(qa: Qa) -> None:
    cid = qa.conversation()
    qa.db.state.usage[uuid.uuid4()] = (150, 0)
    response = qa.ask(cid)
    body = assert_error_shape(response, 429, "global_limit")
    assert "busy today" in body["message"] and qa.claude.requests == []


def test_a_missing_migration_is_503_with_the_usual_shape_and_no_question_text_logged(
    qa: Qa, caplog: pytest.LogCaptureFixture
) -> None:
    """TD-105: the API deployed before migration 012 refuses every counted question."""
    from psycopg import errors as pg_errors

    from app.db.repositories import messages as messages_repo

    qa.db.fail_on[messages_repo._CLAIM_QUESTION_SQL] = lambda: pg_errors.UndefinedTable(
        'relation "ops.daily_question_totals" does not exist'
    )
    cid = qa.conversation()
    with caplog.at_level(logging.DEBUG):
        response = qa.ask(cid, "Secret margin plan for Acme?")
    assert_error_shape(response, 503, "service_unavailable")
    assert "012_daily_question_totals is not applied" in caplog.text
    assert "Acme" not in caplog.text and "Secret margin" not in caplog.text
    assert qa.db.state.messages == [] and qa.claude.requests == []


def test_an_llm_failure_is_the_usual_error_shape_and_the_question_failed(qa: Qa) -> None:
    from tests.ai.fakes import error_response

    qa.claude.responses += [error_response(503)] * 3
    cid, cmid = qa.conversation(), uuid.uuid4()
    response = qa.ask(cid, cmid=cmid)
    assert_error_shape(response, 503, "llm_unavailable")
    [row] = message_rows(qa.db, client_message_id=cmid)
    assert row["status"] == "failed"


def test_a_busy_claude_is_503_llm_busy_with_the_retry_after_header(qa: Qa) -> None:
    from tests.ai.fakes import error_response

    # Busy for longer than the question may wait: llm_busy at once, no retry inside the call.
    qa.claude.responses.append(
        error_response(429, {"retry-after-ms": "120000", "retry-after": "120"})
    )
    cid, cmid = qa.conversation(), uuid.uuid4()
    response = qa.ask(cid, cmid=cmid)
    body = assert_error_shape(response, 503, "llm_busy")
    assert body["retry_after"] == 120 and response.headers["Retry-After"] == "120"  # TD-098


def test_the_json_route_waits_at_most_question_wait_s(
    build_qa: QaFactory, short_calls: None
) -> None:
    qa = build_qa(question_deadline_s=0.5, question_wait_s=1.0)
    release = threading.Event()
    qa.claude.responses.append(blocked(release, routed()))
    cid, cmid = qa.conversation(), uuid.uuid4()
    started = time.monotonic()
    response = qa.ask(cid, cmid=cmid)
    assert_error_shape(response, 409, "question_in_progress")
    assert time.monotonic() - started < 3
    assert qa.ask(cid, cmid=cmid).status_code == 409  # still running: no second run
    release.set()
    qa.wait_idle()
    saved = qa.ask(cid, cmid=cmid)  # the job finished and saved its answer meanwhile
    assert saved.status_code == 200 and saved.json()["explanation_source"] == "template"
    assert len(qa.claude.requests) == 1


def test_simultaneous_identical_requests_run_once(build_qa: QaFactory) -> None:
    qa = build_qa()
    release = threading.Event()
    qa.claude.responses += [
        blocked(release, routed({"question": "Which period?"}, "ask_clarification"))
    ]
    cid, cmid = qa.conversation(), uuid.uuid4()
    results: list[Any] = []

    def ask() -> None:
        results.append(qa.ask(cid, cmid=cmid))

    threads = [threading.Thread(target=ask) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(0.3)
    release.set()
    for t in threads:
        t.join(10)
    codes = sorted(r.status_code for r in results)
    assert codes.count(200) >= 1 and set(codes) <= {200, 409}
    assert len(qa.claude.requests) == 1 and qa.db.state.usage[qa.api.owner][0] == 1


# ----- slots -----


def test_a_full_server_refuses_only_new_runs(build_qa: QaFactory) -> None:
    qa = build_qa(max_concurrent_questions=1)
    qa.claude.responses += [routed({"question": "Which?"}, "ask_clarification")]
    cid, answered = qa.conversation(), uuid.uuid4()
    assert qa.ask(cid, cmid=answered).status_code == 200
    release = threading.Event()
    qa.claude.responses.append(
        blocked(release, routed({"question": "Which?"}, "ask_clarification"))
    )
    running = uuid.uuid4()
    thread = threading.Thread(target=qa.ask, args=(cid, QUESTION, running))
    thread.start()
    end = time.monotonic() + 5
    while qa.runner.slots.in_use == 0 and time.monotonic() < end:
        time.sleep(0.01)
    try:
        assert qa.ask(cid, cmid=answered).status_code == 200  # a replay needs no slot
        assert_error_shape(qa.ask(cid, cmid=running), 409, "question_in_progress")
        assert_error_shape(qa.ask(cid, "Other?", answered), 422, "invalid_parameters")
        assert_error_shape(qa.ask(cid, user=qa.api.stranger), 404, "not_found")
        fresh = uuid.uuid4()
        response = qa.ask(cid, cmid=fresh)
        busy = assert_error_shape(response, 503, "service_unavailable")
        assert busy["retry_after"] == 5 and response.headers["Retry-After"] == "5"  # TD-098
        assert message_rows(qa.db, client_message_id=fresh) == []
    finally:
        release.set()
        thread.join(10)
    qa.wait_idle()
    assert qa.runner.slots.in_use == 0


def test_a_thread_that_cannot_start_releases_the_slot_and_fails_the_question(
    qa: Qa, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid, cmid = qa.conversation(), uuid.uuid4()

    def refuse(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    response = qa.ask(cid, cmid=cmid)
    assert_error_shape(response, 503, "service_unavailable")
    assert qa.runner.slots.in_use == 0
    [row] = message_rows(qa.db, client_message_id=cmid)
    assert row["status"] == "failed"


# ----- the stream -----


def test_the_stream_sends_stages_then_one_result(build_qa: QaFactory) -> None:
    qa = build_qa()
    qa.claude.responses += [routed(), qa.good_draft()]
    response = qa.ask(qa.conversation(), stream=True)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    got = [e for e in events(response.text) if e[0] != "heartbeat"]
    names = [e[0] for e in got]
    assert names[-1] == "result" and names.count("result") == 1 and "error" not in names
    stages = [data["stage"] for name, data in got if name == "stage"]
    assert stages == [
        "understanding",
        "choosing",
        "validating",
        "calculating",
        "explaining",
        "checking",
    ]
    assert got[-1][1]["data"]["kind"] == "answer"


def test_a_failed_question_ends_the_stream_with_one_error_event(qa: Qa) -> None:
    from tests.ai.fakes import error_response

    qa.claude.responses += [error_response(503)] * 3
    response = qa.ask(qa.conversation(), stream=True)
    got = [e for e in events(response.text) if e[0] != "heartbeat"]
    assert got[-1][0] == "error" and [e[0] for e in got].count("error") == 1
    error = got[-1][1]["error"]
    assert error["code"] == "llm_unavailable" and error["request_id"].startswith("req_")
    assert set(error) == {"code", "message", "request_id", "retry_after"}


def test_errors_before_the_stream_are_normal_http_errors(qa: Qa) -> None:
    cid = qa.conversation()
    response = qa.ask(cid, user=qa.api.stranger, stream=True)
    assert_error_shape(response, 404, "not_found")


def test_a_repeated_answered_question_streams_its_saved_answer(build_qa: QaFactory) -> None:
    qa = build_qa()
    qa.claude.responses += [routed(), qa.good_draft()]
    cid, cmid = qa.conversation(), uuid.uuid4()
    saved = qa.ask(cid, cmid=cmid).json()
    replay = qa.ask(cid, cmid=cmid, stream=True)
    assert events(replay.text) == [("result", {"event": "result", "data": saved})]


def test_heartbeats_flow_while_claude_is_working(build_qa: QaFactory) -> None:
    qa = build_qa(sse_heartbeat_s=0.05)
    release = threading.Event()
    qa.claude.responses.append(
        blocked(release, routed({"question": "Which?"}, "ask_clarification"))
    )
    cid = qa.conversation()
    timer = threading.Timer(0.5, release.set)  # Claude "works" for half a second
    timer.start()
    response = qa.ask(cid, stream=True)
    timer.join()
    got = events(response.text)
    choosing = next(i for i, (_, d) in enumerate(got) if d and d.get("stage") == "choosing")
    assert ("heartbeat", None) in got[choosing:] and got[-1][0] == "result"


def test_the_stream_ends_with_in_progress_at_the_wait_limit(
    build_qa: QaFactory, short_calls: None
) -> None:
    qa = build_qa(question_deadline_s=0.5, question_wait_s=1.0, sse_heartbeat_s=0.2)
    release = threading.Event()
    qa.claude.responses.append(
        blocked(release, routed({"question": "Which?"}, "ask_clarification"))
    )
    cid, cmid = qa.conversation(), uuid.uuid4()
    response = qa.ask(cid, cmid=cmid, stream=True)
    got = [e for e in events(response.text) if e[0] != "heartbeat"]
    assert got[-1][0] == "error" and got[-1][1]["error"]["code"] == "question_in_progress"
    release.set()
    qa.wait_idle()
    assert qa.ask(cid, cmid=cmid).json()["kind"] == "clarification"


# ----- shutdown -----


def test_shutdown_marks_running_questions_failed_before_closing_the_pool(
    build_qa: QaFactory, monkeypatch: pytest.MonkeyPatch, short_calls: None
) -> None:
    # uvicorn (and TestClient) wait for open requests before the lifespan shutdown runs, so
    # the request ends first (409 at the wait limit) while its job is still running.
    qa = build_qa(question_deadline_s=0.5, question_wait_s=1.0, shutdown_wait_s=0.2)
    release = threading.Event()
    qa.claude.responses.append(
        blocked(release, routed({"question": "Which?"}, "ask_clarification"))
    )
    cid, cmid = qa.conversation(), uuid.uuid4()
    assert_error_shape(qa.ask(cid, cmid=cmid), 409, "question_in_progress")
    assert qa.runner.running == 1
    status_at_close: list[str] = []
    real_close = qa.db.close

    def close(timeout: float = 0) -> None:
        status_at_close.extend(m["status"] for m in message_rows(qa.db, client_message_id=cmid))
        real_close(timeout)

    monkeypatch.setattr(qa.db, "close", close)
    started = time.monotonic()
    qa.close()  # runs the lifespan shutdown
    assert time.monotonic() - started < 3
    assert status_at_close == ["failed"]  # marked before the pool closed
    release.set()
    qa.wait_idle()
    assert [m["status"] for m in message_rows(qa.db, client_message_id=cmid)] == ["failed"]
    assert message_rows(qa.db, role="assistant") == []  # the late job wrote nothing


def test_a_closing_server_refuses_new_questions_with_the_retry_after_header(qa: Qa) -> None:
    cid, cmid = qa.conversation(), uuid.uuid4()
    assert qa.runner.shutdown(0) == 0  # nothing running: it only stops taking questions
    response = qa.ask(cid, cmid=cmid)
    body = assert_error_shape(response, 503, "service_unavailable")
    assert "restarting" in body["message"]
    assert body["retry_after"] == 5 and response.headers["Retry-After"] == "5"  # TD-098
    assert message_rows(qa.db, client_message_id=cmid) == []
    assert qa.claude.requests == []


def test_a_guest_cannot_start_a_conversation_on_a_non_demo_dataset(qa: Qa) -> None:
    # Even one the guest's own id owns (security review L1): guests ask about the demo only.
    response = qa.client.post(
        "/api/conversations",
        json={"dataset_id": str(qa.dataset_id)},
        headers=qa.api.auth(qa.api.owner, guest=True),
    )
    assert_error_shape(response, 404, "not_found")
    assert qa.db.state.conversations == {}


# ----- PATCH and DELETE /api/conversations/{id} -----


def _rename(qa: Qa, cid: uuid.UUID, body: Any, **auth: Any) -> Any:
    user = auth.pop("user", qa.api.owner)
    return qa.client.patch(
        f"/api/conversations/{cid}", json=body, headers=qa.api.auth(user, **auth)
    )


def _runs_of(qa: Qa, cid: uuid.UUID) -> list[dict[str, Any]]:
    return [r for r in qa.db.state.runs if r["conversation_id"] == cid]


def _delete(qa: Qa, cid: uuid.UUID, **auth: Any) -> Any:
    user = auth.pop("user", qa.api.owner)
    return qa.client.delete(f"/api/conversations/{cid}", headers=qa.api.auth(user, **auth))


def test_a_rename_trims_the_title_and_returns_the_conversation(qa: Qa) -> None:
    cid = qa.conversation()
    created = qa.db.state.conversations[cid]["created_at"]
    response = _rename(qa, cid, {"title": "  Q4 review  "})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == str(cid) and body["dataset_id"] == str(qa.dataset_id)
    assert body["title"] == "Q4 review" and qa.db.state.conversations[cid]["title"] == "Q4 review"
    assert body["created_at"].startswith(created.isoformat()[:19])


def test_a_rename_keeps_the_conversations_place(qa: Qa) -> None:
    """Migration 006: the list is ordered by updated_at, and a rename does not change it."""
    cid = qa.conversation()
    before = qa.db.state.conversations[cid]["updated_at"]
    assert _rename(qa, cid, {"title": "Q4 review"}).status_code == 200
    assert qa.db.state.conversations[cid]["updated_at"] == before


def test_the_same_title_after_trimming_writes_nothing(qa: Qa) -> None:
    cid = qa.conversation()
    assert _rename(qa, cid, {"title": "Q4 review"}).status_code == 200
    before = dict(qa.db.state.conversations[cid])
    response = _rename(qa, cid, {"title": "  Q4 review "})
    assert response.status_code == 200 and response.json()["title"] == "Q4 review"
    assert qa.db.state.conversations[cid] == before


@pytest.mark.parametrize(
    "body",
    [{"title": ""}, {"title": "   "}, {"title": "x" * 201}, {}, {"title": "ok", "pinned": True}],
    ids=["empty", "blank", "too-long", "missing", "unknown-field"],
)
def test_a_bad_rename_body_is_422_and_changes_nothing(qa: Qa, body: Any) -> None:
    cid = qa.conversation()
    assert_error_shape(_rename(qa, cid, body), 422, "invalid_parameters")
    assert qa.db.state.conversations[cid]["title"] == "New conversation"


def test_a_title_of_200_characters_is_accepted(qa: Qa) -> None:
    cid = qa.conversation()
    assert _rename(qa, cid, {"title": "x" * 200}).status_code == 200


def test_renaming_another_users_or_a_missing_conversation_is_404(qa: Qa) -> None:
    cid = qa.conversation()
    assert_error_shape(_rename(qa, cid, {"title": "Mine"}, user=qa.api.stranger), 404, "not_found")
    assert_error_shape(_rename(qa, uuid.uuid4(), {"title": "Mine"}), 404, "not_found")
    assert qa.db.state.conversations[cid]["title"] == "New conversation"


def test_guests_rename_and_delete_their_own_conversations(qa: Qa) -> None:
    qa.db.mark_demo(qa.dataset_id)
    guest = uuid.uuid4()
    cid = qa.conversation(guest, guest=True)
    assert _rename(qa, cid, {"title": "Demo"}, user=guest, guest=True).status_code == 200
    assert _delete(qa, cid, user=guest, guest=True).status_code == 204
    assert cid not in qa.db.state.conversations


def test_rename_and_delete_need_a_token(qa: Qa) -> None:
    cid = qa.conversation()
    patch = qa.client.patch(f"/api/conversations/{cid}", json={"title": "x"})
    assert_error_shape(patch, 401, "unauthorized")
    assert_error_shape(qa.client.delete(f"/api/conversations/{cid}"), 401, "unauthorized")


def test_a_delete_removes_messages_keeps_cleared_runs_and_never_lowers_the_count(
    build_qa: QaFactory,
) -> None:
    qa = build_qa()
    qa.claude.responses += [routed(), qa.good_draft()]
    cid, keep = qa.conversation(), qa.conversation()
    assert qa.ask(cid).status_code == 200
    assert qa.db.state.messages and _runs_of(qa, cid)
    counted = qa.db.state.usage[qa.api.owner][0]
    asked = {r["id"] for r in _runs_of(qa, cid)}
    response = _delete(qa, cid)
    assert response.status_code == 204 and response.content == b""
    assert cid not in qa.db.state.conversations and keep in qa.db.state.conversations
    assert qa.db.state.messages == [] and _runs_of(qa, cid) == []
    kept = [r for r in qa.db.state.runs if r["id"] in asked]  # cost records (migration 007)
    assert len(kept) == len(asked) and all(r["conversation_id"] is None for r in kept)
    assert all(r["parameters_json"] == {} and r["result_json"] is None for r in kept)
    assert all(r["chart_spec_json"] is None for r in kept)
    assert any(r["model"] and r["input_tokens"] for r in kept)
    assert qa.db.state.usage[qa.api.owner][0] == counted == 1
    assert_error_shape(qa.ask(cid), 404, "not_found")  # the conversation is gone
    assert qa.db.state.usage[qa.api.owner][0] == 1  # a 404 claim is never counted
    assert_error_shape(_delete(qa, cid), 404, "not_found")  # and a second delete is a 404


def test_deleting_another_users_or_a_missing_conversation_is_404(qa: Qa) -> None:
    cid = qa.conversation()
    assert_error_shape(_delete(qa, cid, user=qa.api.stranger), 404, "not_found")
    assert_error_shape(_delete(qa, uuid.uuid4()), 404, "not_found")
    assert cid in qa.db.state.conversations


def test_a_delete_while_the_question_is_answered_saves_nothing(build_qa: QaFactory) -> None:
    qa = build_qa()
    release = threading.Event()
    qa.claude.responses += [routed(), blocked(release, qa.good_draft())]
    cid = qa.conversation()
    answer: list[Any] = []
    asking = threading.Thread(target=lambda: answer.append(qa.ask(cid)))
    asking.start()
    end = time.monotonic() + 10
    while len(qa.claude.requests) < 2 and time.monotonic() < end:  # explaining now
        time.sleep(0.01)
    assert _delete(qa, cid).status_code == 204
    release.set()
    asking.join(10)
    assert_error_shape(answer[0], 404, "not_found")
    qa.wait_idle()
    assert qa.db.state.messages == [] and _runs_of(qa, cid) == []
    assert qa.db.state.usage[qa.api.owner][0] == 1  # counted once, never lowered
    # Nothing is left behind for the next question.
    qa.claude.responses += [routed(), qa.good_draft()]
    assert qa.ask(qa.conversation()).status_code == 200


def test_a_rename_while_the_question_is_answered_does_not_affect_it(build_qa: QaFactory) -> None:
    qa = build_qa()
    release = threading.Event()
    qa.claude.responses += [routed(), blocked(release, qa.good_draft())]
    cid = qa.conversation()
    answer: list[Any] = []
    asking = threading.Thread(target=lambda: answer.append(qa.ask(cid)))
    asking.start()
    end = time.monotonic() + 10
    while len(qa.claude.requests) < 2 and time.monotonic() < end:
        time.sleep(0.01)
    assert _rename(qa, cid, {"title": "Renamed"}).status_code == 200
    release.set()
    asking.join(10)
    assert answer[0].status_code == 200 and answer[0].json()["kind"] == "answer"
    assert qa.db.state.conversations[cid]["title"] == "Renamed"
    assert len(message_rows(qa.db, role="assistant")) == 1


# ----- a draft as Claude wrote it stays in memory (TD-053) -----
# The orchestrator returns each checked draft in Outcome.explanation for the evaluation. A
# rejected draft carries a marker word that no check echoes; the tests look for it in
# everything a question leaves behind: the JSON response, the stream, the saved run, the saved
# messages and the logs (records with their fields, and the console), when the regeneration
# is accepted and when the explanation fails and the template answers.

MARKER = "Zanzibarquokka"


def rejected_draft(n: int) -> object:
    # An invented amount, so grounding rejects the draft; the marker is in the headline,
    # details and caveats so no field is missed.
    body = {
        "headline": f"{MARKER} sales were $9{n},999,999.99.",
        "details": [f"{MARKER} detail {n}."],
        "caveats": [f"{MARKER} caveat."],
    }
    return json_response(message([thinking(), text(json.dumps(body))]))


def _everything(qa: Qa, response_text: str, caplog: pytest.LogCaptureFixture, out: str) -> str:
    state = qa.db.state
    logs = [f"{r.getMessage()} {vars(r)!r}" for r in caplog.records]
    return "\n".join([response_text, repr(state.runs), repr(state.messages), *logs, out])


@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
@pytest.mark.parametrize("retry_accepted", [True, False], ids=["retry_accepted", "template"])
def test_a_rejected_draft_never_leaves_memory(
    build_qa: QaFactory,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    stream: bool,
    retry_accepted: bool,
) -> None:
    caplog.set_level(logging.DEBUG)
    qa = build_qa()
    second = qa.good_draft() if retry_accepted else rejected_draft(2)
    qa.claude.responses += [routed(), rejected_draft(1), second]
    cid = qa.conversation()
    response = qa.ask(cid, stream=stream)
    qa.wait_idle()
    assert response.status_code == 200, response.text
    answer = (
        [d["data"] for name, d in events(response.text) if name == "result"][0]
        if stream
        else response.json()
    )
    source = "ai" if retry_accepted else "template"
    assert answer["kind"] == "answer" and answer["explanation_source"] == source
    assert any(r.getMessage() for r in caplog.records)  # the logs were captured

    # Both drafts were read and checked (the retry was asked for), so the marker was there to
    # leak; tests/ai/test_orchestrator.py checks it reaches Outcome.explanation.
    assert len(qa.claude.requests) == 3

    everything = _everything(qa, response.text, caplog, capsys.readouterr().out)
    assert MARKER not in everything
    assert "9" + "1,999,999.99" not in everything  # the rejected amount
    assert len(_runs_of(qa, cid)) == 1 and message_rows(qa.db, conversation_id=cid)
    assert uuid.UUID(answer["message_id"])
