"""Liveness and startup: no external service is contacted until a request needs it."""

from __future__ import annotations

import logging
import socket
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.factory import create_app
from tests.conftest import ALLOWED_ORIGIN, PRODUCTION_DATABASE_URL, SUPABASE_URL, make_settings


def test_health_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Request-ID"].startswith("req_")


def test_request_ids_are_unique(client: TestClient) -> None:
    ids = {client.get("/health").headers["X-Request-ID"] for _ in range(5)}
    assert len(ids) == 5


def test_client_supplied_request_id_is_not_trusted(client: TestClient) -> None:
    response = client.get("/health", headers={"X-Request-ID": "attacker-chosen"})
    assert response.headers["X-Request-ID"] != "attacker-chosen"


def test_startup_and_health_make_no_outbound_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[Any] = []

    real_connect = socket.socket.connect

    def guarded_connect(sock: socket.socket, address: Any) -> None:
        # The event loop's own self-pipe connects to loopback on Windows; anything else is an
        # outbound connection.
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1"):
            attempts.append(address)
            raise AssertionError(f"outbound connection attempted to {address!r}")
        real_connect(sock, address)

    def refuse_create_connection(address: Any, *args: Any, **kwargs: Any) -> None:
        attempts.append(address)
        raise AssertionError(f"outbound connection attempted to {address!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "create_connection", refuse_create_connection)

    # Dummy settings like scripts/container_smoke.py: nothing here is reachable.
    settings = make_settings(
        app_env="smoke",
        supabase_url="https://smoke.supabase.co",
        database_url="postgresql://smoke:smoke@db.invalid:5432/smoke",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
    assert attempts == []
    assert app.state.database.is_open is False


def test_the_api_carries_the_product_name() -> None:
    """The product is SalesInPlain (owner, 2026-12-30); openapi.json publishes this title."""
    assert create_app(make_settings()).openapi()["info"]["title"] == "SalesInPlain API"


def test_docs_hidden_outside_development() -> None:
    with TestClient(
        create_app(make_settings(app_env="production", database_url=PRODUCTION_DATABASE_URL))
    ) as client:
        assert client.get("/docs").status_code == 404


def test_app_env_unset_is_production(monkeypatch: pytest.MonkeyPatch) -> None:
    # Security review step 7.4 (B-L2): a deploy that loses APP_ENV hides the docs.
    monkeypatch.delenv("APP_ENV", raising=False)
    unset = Settings(
        _env_file=None,
        cors_origins=ALLOWED_ORIGIN,
        supabase_url=SUPABASE_URL,
        supabase_secret_key="test-not-a-key",
        database_url=PRODUCTION_DATABASE_URL,
        anthropic_api_key="test-not-a-key",
    )
    assert unset.app_env == "production" and unset.log_level == "INFO"
    with TestClient(create_app(unset)) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404


def test_one_request_log_line_with_route_template_and_hashed_user(
    app: Any, make_token: Any, caplog: pytest.LogCaptureFixture
) -> None:
    @app.get("/items/{item_id}")
    def item(item_id: str) -> dict[str, str]:
        return {"id": item_id}

    @app.get("/api/me/{other_id}")
    def other(other_id: uuid.UUID) -> dict[str, str]:
        return {"id": str(other_id)}

    user_id = str(uuid.uuid4())
    token = make_token(sub=user_id)
    caplog.set_level(logging.INFO, logger="app.request")
    with TestClient(app) as client:
        client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
        client.get("/items/abc-123")
        client.get("/api/me/9F1C2D3E-AAAA-BBBB-CCCC-123456789ABC")
        client.get("/no/such/path/secret")
    lines = [r for r in caplog.records if r.name == "app.request" and r.msg == "request"]
    assert [r.fields["route"] for r in lines] == [
        "/api/me",
        "/items/{item_id}",
        "/api/me/{other_id}",
        "unmatched",
    ]
    assert lines[0].fields["status"] == 200
    assert len(lines[0].fields["user"]) == 12
    text = caplog.text + " ".join(str(r.fields) for r in lines)
    for leaked in (user_id, token, "abc-123", "9F1C2D3E", "9f1c2d3e", "secret"):
        assert leaked not in text
