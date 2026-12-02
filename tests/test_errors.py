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
