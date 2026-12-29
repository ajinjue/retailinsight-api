"""Every failure uses the Appendix C shape and never leaks internals."""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import (
    AppError,
    DailyLimitError,
    LlmBusyError,
    QuestionInProgressError,
    ServiceUnavailableError,
)
from tests.conftest import assert_error_shape
from tests.test_security_headers import EVERYWHERE

DATASET_ID = "00000000-0000-4000-8000-000000000001"


def test_unknown_route_is_not_found(client: TestClient) -> None:
    assert_error_shape(client.get("/nope"), 404, "not_found")


def test_wrong_method_is_not_found(client: TestClient) -> None:
    assert_error_shape(client.post("/health"), 404, "not_found")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("DELETE", "/api/me"),  # wrong method on a route of the included /api router
        ("PUT", f"/api/datasets/{DATASET_ID}/prepare/apply"),  # same, two routers deep
        ("GET", f"/api/datasets/{DATASET_ID}/nope"),  # unknown path inside the /api prefix
    ],
)
def test_misses_inside_the_api_routers_are_not_found_with_headers(
    client: TestClient, method: str, path: str
) -> None:
    # FastAPI 0.168.5 rewrote request-time matching inside included routers: a miss there
    # must still be the Appendix C 404, before any handler or dependency runs.
    response = client.request(method, path)
    assert_error_shape(response, 404, "not_found")
    for name, value in EVERYWHERE.items():
        assert response.headers[name] == value
    assert response.headers["cache-control"] == "no-store"


def test_validation_error_is_invalid_parameters(app: FastAPI) -> None:
    @app.get("/echo/{n}")
    def echo(n: int) -> dict[str, int]:
        return {"n": n}

    with TestClient(app) as client:
        response = client.get("/echo/secret-value-123")
    error = assert_error_shape(response, 422, "invalid_parameters")
    assert "secret-value-123" not in response.text
    assert "path.n" in error["message"]


def test_unexpected_exception_is_internal_error(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("internal detail: db password is hunter2")

    with TestClient(app, raise_server_exceptions=False) as client:
        caplog.set_level(logging.ERROR)
        response = client.get("/boom")
    error = assert_error_shape(response, 500, "internal_error")
    assert "hunter2" not in response.text
    assert "RuntimeError" not in response.text
    # The detail is in the logs, linked by the request id.
    logged = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert logged
    assert logged[-1].exc_info is not None
    assert error["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (400, "invalid_parameters"),
        (413, "file_too_large"),
        (429, "daily_limit"),
        (418, "internal_error"),
        (502, "internal_error"),
    ],
)
def test_unmapped_http_errors_keep_a_matching_status(app: FastAPI, status: int, code: str) -> None:
    from starlette.exceptions import HTTPException

    @app.get("/raise")
    def raise_http() -> None:
        raise HTTPException(status_code=status, detail="internal detail xyz")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/raise")
    expected_status = status if code != "internal_error" else 500
    assert_error_shape(response, expected_status, code)
    assert "internal detail xyz" not in response.text


def test_mapped_http_error_keeps_its_headers(app: FastAPI) -> None:
    from starlette.exceptions import HTTPException

    @app.get("/throttled")
    def throttled() -> None:
        raise HTTPException(status_code=429, headers={"Retry-After": "7"})

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/throttled")
    assert_error_shape(response, 429, "daily_limit")
    assert response.headers["Retry-After"] == "7"


# TD-098: a 429 or 503 with retry_after in the body also sends it as a Retry-After header.
@pytest.mark.parametrize(
    ("error", "status", "code", "header"),
    [
        (ServiceUnavailableError(retry_after=5), 503, "service_unavailable", "5"),
        (LlmBusyError(retry_after=120), 503, "llm_busy", "120"),
        (DailyLimitError(retry_after=30), 429, "daily_limit", "30"),
        (QuestionInProgressError(), 409, "question_in_progress", None),  # not defined for 409
        (ServiceUnavailableError(), 503, "service_unavailable", None),  # nothing to mirror
    ],
)
def test_retry_after_in_the_body_is_also_the_header(
    app: FastAPI, error: AppError, status: int, code: str, header: str | None
) -> None:
    @app.get("/later")
    def later() -> None:
        raise error

    with TestClient(app) as client:
        response = client.get("/later")
    body = assert_error_shape(response, status, code)
    assert response.headers.get("Retry-After") == header
    assert len(response.headers.get_list("retry-after")) == (header is not None)
    if header is not None:
        assert str(body["retry_after"]) == header


def test_a_callers_own_retry_after_header_wins_and_is_sent_once(app: FastAPI) -> None:
    @app.get("/later")
    def later() -> None:
        raise ServiceUnavailableError(retry_after=10, headers={"retry-after": "99"})

    with TestClient(app) as client:
        response = client.get("/later")
    body = assert_error_shape(response, 503, "service_unavailable")
    assert body["retry_after"] == 10
    assert response.headers.get_list("retry-after") == ["99"]
