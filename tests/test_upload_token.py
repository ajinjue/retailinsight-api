"""The upload's token is verified before its body is read (security review step 7.4, B-L5).

Driven at the ASGI edge so the test sees whether the body was ever received; the JWKS endpoint
is faked at urllib's opener (tests/conftest.py).
"""

from __future__ import annotations

import json
import logging
from typing import Any

import anyio
import pytest
from fastapi import FastAPI

from tests.conftest import ALLOWED_ORIGIN, FakeJwksEndpoint, TokenFactory


def call(app: FastAPI, token: str) -> tuple[dict[str, Any], dict[str, Any], int]:
    """POST /api/datasets with a 2 MB declared multipart body: the start message, the JSON
    body, and how many times the body was asked for."""
    asked = 0
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal asked
        asked += 1
        return {"type": "http.request", "body": b"x" * 1024, "more_body": True}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/api/datasets",
        "raw_path": b"/api/datasets",
        "query_string": b"",
        "root_path": "",
        "server": ("test", 443),
        "client": ("127.0.0.1", 5000),
        "headers": [
            (b"authorization", f"Bearer {token}".encode()),
            (b"content-type", b"multipart/form-data; boundary=x"),
            (b"content-length", str(2 * 1024 * 1024).encode()),
            (b"origin", ALLOWED_ORIGIN.encode()),
        ],
        "state": {},
    }
    anyio.run(app, scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start, json.loads(body), asked


def header(start: dict[str, Any], name: bytes) -> str | None:
    return next((v.decode() for k, v in start["headers"] if k.lower() == name), None)


def assert_refused(start: dict[str, Any], body: dict[str, Any], status: int, code: str) -> None:
    assert start["status"] == status
    assert body["error"]["code"] == code
    # The same answer the route gives, with CORS and the request id.
    assert header(start, b"access-control-allow-origin") == ALLOWED_ORIGIN
    request_id = header(start, b"x-request-id")
    assert request_id and body["error"]["request_id"] == request_id


@pytest.mark.parametrize(
    "bad", ["expired", "wrong audience", "not a token", "unknown kid while keys are fresh"]
)
def test_a_bad_token_is_refused_before_the_body_is_read(
    app: FastAPI, make_token: TokenFactory, bad: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    if bad == "unknown kid while keys are fresh":
        app.state.token_verifier.verify(make_token())  # the keys are fetched and fresh
    token = {
        "expired": lambda: make_token(expires_in=-3600),
        "wrong audience": lambda: make_token(aud="other"),
        "not a token": lambda: "not-a-token",
        "unknown kid while keys are fresh": lambda: make_token(kid="unknown-kid"),
    }[bad]()
    start, body, asked = call(app, token)
    assert_refused(start, body, 401, "unauthorized")
    assert header(start, b"www-authenticate") == "Bearer"
    assert asked == 0
    assert token not in caplog.text


def test_keys_that_cannot_be_fetched_give_503_before_the_body_is_read(
    app: FastAPI, make_token: TokenFactory, jwks_endpoint: FakeJwksEndpoint
) -> None:
    jwks_endpoint.fail_with_unreachable()
    start, body, asked = call(app, make_token())
    assert_refused(start, body, 503, "service_unavailable")
    assert header(start, b"retry-after") is not None
    assert asked == 0


def test_a_guest_upload_is_refused_before_the_body_is_read(
    app: FastAPI, make_token: TokenFactory
) -> None:
    start, body, asked = call(app, make_token(is_anonymous=True))
    assert_refused(start, body, 403, "guest_not_allowed")
    assert asked == 0


def test_an_upload_over_the_request_limit_is_refused_before_the_body_is_read(
    jwks_endpoint: FakeJwksEndpoint, fake_pool: Any, make_token: TokenFactory
) -> None:
    from app.factory import create_app
    from tests.conftest import make_settings

    app = create_app(make_settings(rate_limit_burst=1, rate_limit_per_minute=1))
    token = make_token()
    app.state.rate_limits.check(app.state.token_verifier.verify(token), "general")
    start, body, asked = call(app, token)
    assert_refused(start, body, 429, "rate_limited")
    assert asked == 0


def test_two_authorization_headers_are_refused(app: FastAPI, make_token: TokenFactory) -> None:
    """The middleware and the route would read different headers: neither is trusted."""
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        raise AssertionError("the body was read")

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    good, other = make_token(), make_token()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/api/datasets",
        "raw_path": b"/api/datasets",
        "query_string": b"",
        "root_path": "",
        "server": ("test", 443),
        "client": ("127.0.0.1", 5000),
        "headers": [
            (b"authorization", f"Bearer {good}".encode()),
            (b"authorization", f"Bearer {other}".encode()),
        ],
        "state": {},
    }
    anyio.run(app, scope, receive, send)
    assert next(m for m in sent if m["type"] == "http.response.start")["status"] == 401
