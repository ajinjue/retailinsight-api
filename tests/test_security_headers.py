"""Security response headers (security review step 7.4, B-L3)."""

from __future__ import annotations

from typing import Any

import anyio
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from app.factory import create_app
from app.security_headers import SecurityHeadersMiddleware
from tests.conftest import ALLOWED_ORIGIN, make_settings

EVERYWHERE = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
}


def test_every_answer_carries_the_headers_and_api_answers_are_not_stored() -> None:
    with TestClient(create_app(make_settings())) as client:
        health = client.get("/health")
        refused = client.get("/api/me", headers={"Origin": ALLOWED_ORIGIN})
    for name, value in EVERYWHERE.items():
        assert health.headers[name] == value
        assert refused.headers[name] == value
    assert "cache-control" not in health.headers
    # An error answer under /api too, with its CORS header and request id kept.
    assert refused.status_code == 401
    assert refused.headers["cache-control"] == "no-store"
    assert refused.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert refused.headers["x-request-id"]


async def _run(app: Any, path: str = "/api/x") -> list[Message]:
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {"type": "http", "path": path, "method": "GET", "headers": []}
    await SecurityHeadersMiddleware(app)(scope, receive, send)
    return sent


def test_a_header_the_route_set_is_never_replaced() -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"Cache-Control", b"no-cache"), (b"X-Frame-Options", b"SAMEORIGIN")],
            }
        )
        await send({"type": "http.response.body", "body": b"{}"})

    start = anyio.run(_run, app)[0]
    headers = start["headers"]
    assert (b"Cache-Control", b"no-cache") in headers
    assert (b"X-Frame-Options", b"SAMEORIGIN") in headers
    names = [name.lower() for name, _ in headers]
    assert names.count(b"cache-control") == 1 and names.count(b"x-frame-options") == 1
    assert (b"x-content-type-options", b"nosniff") in headers


def test_a_streamed_answer_arrives_chunk_by_chunk() -> None:
    """Each chunk reaches the client before the app sends the next one: nothing is buffered."""
    delivered: list[bytes] = []
    seen_before_next: list[list[bytes]] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for chunk in (b"event: stage\n\n", b"event: stage\n\n", b"event: result\n\n"):
            seen_before_next.append(list(delivered))
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def run() -> None:
        async def receive() -> Message:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: Message) -> None:
            if message["type"] == "http.response.body" and message.get("body"):
                delivered.append(message["body"])

        scope = {"type": "http", "path": "/api/conversations/x/messages/stream", "headers": []}
        await SecurityHeadersMiddleware(app)(scope, receive, send)

    anyio.run(run)
    assert seen_before_next == [[], [b"event: stage\n\n"], [b"event: stage\n\n"] * 2]
    assert delivered == [b"event: stage\n\n", b"event: stage\n\n", b"event: result\n\n"]


def test_other_scopes_pass_through() -> None:
    calls: list[str] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        calls.append(scope["type"])

    async def run() -> None:
        async def receive() -> Message:
            return {"type": "lifespan.startup"}

        async def send(message: Message) -> None:
            return None

        await SecurityHeadersMiddleware(app)({"type": "lifespan"}, receive, send)

    anyio.run(run)
    assert calls == ["lifespan"]
