"""Every failure uses the Appendix C shape and never leaks internals."""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import assert_error_shape


def test_unknown_route_is_not_found(client: TestClient) -> None:
    assert_error_shape(client.get("/nope"), 404, "not_found")


def test_wrong_method_is_not_found(client: TestClient) -> None:
    assert_error_shape(client.post("/health"), 404, "not_found")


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
