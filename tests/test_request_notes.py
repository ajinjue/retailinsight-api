"""One INFO line per request (TD-097): an answer the app gives alone (an outlier_check focus with
rows but no values) is a field of the request line, not a second INFO line.

The route below runs the real explain_result in a thread started with copy_context, as the
question runner does (app/questions/runner.py), so the note crosses the same thread boundary.
Noted fields are fixed app values only, never replace the request line's own fields and never
reach another request's line.
"""

from __future__ import annotations

import contextvars
import logging
import threading
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.ai.explain import explain_result
from app.observability import note_request
from app.schemas.analysis import PresentedResult
from tests.ai.fakes import FakeApi
from tests.test_rows_used_blank_measures import _days, focus

BASE_FIELDS = {"method", "route", "status", "duration_ms", "user"}


def _no_values_answer() -> PresentedResult:
    return focus(_days(["", ""], {}, None))[1]


def _in_thread(work: Any) -> None:
    thread = threading.Thread(target=contextvars.copy_context().run, args=(work,))
    thread.start()
    thread.join()


def _request_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "app.request" and r.msg == "request"]


def _info_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.INFO and r.name.startswith("app")]


def test_an_app_answer_is_a_field_of_the_one_request_line(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    shown = _no_values_answer()
    api = FakeApi([])

    @app.get("/answer")
    def answer() -> dict[str, str]:
        _in_thread(lambda: explain_result(api.client(), "Was Jan 31 unusual?", shown))
        return {"ok": "yes"}

    caplog.set_level(logging.INFO)
    with TestClient(app) as client:
        assert client.get("/answer").status_code == 200
    assert api.requests == []  # no Claude call
    [line] = _info_lines(caplog)
    assert line.msg == "request"
    assert line.fields["app_answer"] == "outlier_check"  # type: ignore[attr-defined]
    assert line.fields["route"] == "/answer"  # type: ignore[attr-defined]


def test_an_app_answer_outside_a_request_is_still_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    explain_result(FakeApi([]).client(), "Was Jan 31 unusual?", _no_values_answer())
    [line] = _info_lines(caplog)
    assert line.msg == "app answer"
    assert line.fields == {"tool": "outlier_check"}  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "name",
    [
        *sorted(BASE_FIELDS),
        "request_id",
        "ts",
        "level",
        "severity",
        "logger",
        "message",
        "question",
    ],
)
def test_a_note_never_replaces_or_adds_another_field(app: FastAPI, name: str) -> None:
    with pytest.raises(ValueError, match="not a request note"):
        note_request(name, "x")


@pytest.mark.parametrize(
    "value",
    ["What were sales on Jan 31?", "Sales Amount", "store_42 ", "", "x" * 65, "Ottawa"],
)
def test_a_note_holds_only_a_fixed_app_value(value: str) -> None:
    with pytest.raises(ValueError, match="not a fixed app value"):
        note_request("app_answer", value)


def test_the_request_line_keeps_its_own_fields(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    @app.get("/noted")
    def noted() -> dict[str, str]:
        assert note_request("app_answer", "outlier_check")
        return {"ok": "yes"}

    caplog.set_level(logging.INFO, logger="app.request")
    with TestClient(app) as client:
        response = client.get("/noted")
    [line] = _request_lines(caplog)
    fields: dict[str, Any] = line.fields  # type: ignore[attr-defined]
    assert fields == {
        "method": "GET",
        "route": "/noted",
        "status": 200,
        "duration_ms": fields["duration_ms"],
        "app_answer": "outlier_check",
    }
    assert isinstance(fields["duration_ms"], float)
    assert response.headers["x-request-id"].startswith("req_")


def test_a_note_never_reaches_another_requests_line(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    release = threading.Event()
    late: list[bool] = []

    def outlives_its_request() -> None:
        release.wait(5)
        late.append(note_request("app_answer", "outlier_check"))

    @app.get("/first")
    def first() -> dict[str, str]:
        assert note_request("app_answer", "outlier_check")
        threading.Thread(
            target=contextvars.copy_context().run, args=(outlives_its_request,)
        ).start()
        return {"ok": "yes"}

    @app.get("/second")
    def second() -> dict[str, str]:
        release.set()  # the first request's job notes while this request runs
        for _ in range(500):
            if late:
                break
            threading.Event().wait(0.01)
        return {"ok": "yes"}

    caplog.set_level(logging.INFO, logger="app.request")
    with TestClient(app) as client:
        client.get("/first")
        client.get("/second")
        client.get("/third-unmatched")
    assert late == [False]  # its request's line was already written: not noted anywhere
    lines = _request_lines(caplog)
    assert [r.fields["route"] for r in lines] == ["/first", "/second", "unmatched"]  # type: ignore[attr-defined]
    assert lines[0].fields["app_answer"] == "outlier_check"  # type: ignore[attr-defined]
    assert "app_answer" not in lines[1].fields  # type: ignore[attr-defined]
    assert "app_answer" not in lines[2].fields  # type: ignore[attr-defined]


def test_a_note_outside_a_request_is_not_kept() -> None:
    assert note_request("app_answer", "outlier_check") is False


def test_every_tool_name_is_a_valid_note() -> None:
    from app.analytics.registry import TOOLS  # the allowlist: every name app_answers could see

    for name in TOOLS:
        assert note_request("app_answer", name) is False  # valid, and no request is open
