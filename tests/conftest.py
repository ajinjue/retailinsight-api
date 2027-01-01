"""Shared fixtures: dummy settings, a local signing key pair and mocked external services.

Only external services are mocked: the JWKS HTTP call is replaced at urllib's opener, so
PyJWT's real caching and refetch logic runs, and psycopg_pool's ConnectionPool is replaced by a
stand-in, so app.db.Database's real code runs. No test contacts the network.
"""

from __future__ import annotations

import io
import json
import os
import socket
import threading
import time
import urllib.error
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import settings as hypothesis_settings

from app.config import Settings
from app.factory import create_app

hypothesis_settings.register_profile("dev", max_examples=50)
hypothesis_settings.register_profile("ci", max_examples=200)
hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))

# Relative periods are the real calendar (owner decision 2026-12-28), so every test runs on a
# pinned clock unless it pins its own: Wednesday Dec 16, 2026, 15:00 UTC (10:00 in Toronto).
PINNED_NOW = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The question flow's clock (app/ai/orchestrator.Deps) for the endpoints, which build
    their own Deps."""
    import app.ai.orchestrator as orchestrator

    monkeypatch.setattr(orchestrator, "_utc_now", lambda: PINNED_NOW)


SUPABASE_URL = "https://test-project.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
ALLOWED_ORIGIN = "https://retailinsight.lovable.app"
# Production settings must name SUPABASE_URL's project (TD-117). The host names the pooler for
# that check, while hostaddr sends any connection to 127.0.0.1:1 without a DNS lookup, as the
# default test address does.
PRODUCTION_DATABASE_URL = (
    "host=aws-0-test.pooler.supabase.com hostaddr=127.0.0.1 port=1"
    " user=postgres.test-project password=test dbname=test"
)
KID = "test-key-1"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "cors_origins": f"{ALLOWED_ORIGIN},http://localhost:8080",
        "supabase_url": SUPABASE_URL,
        "supabase_secret_key": "test-not-a-key",
        "database_url": "postgresql://test:test@127.0.0.1:1/test",
        "anthropic_api_key": "test-not-a-key",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture(scope="session")
def private_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture(scope="session")
def jwks(private_key: ec.EllipticCurvePrivateKey) -> dict[str, Any]:
    public_jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    public_jwk.update({"kid": KID, "alg": "ES256", "use": "sig"})
    return {"keys": [public_jwk]}


TokenFactory = Callable[..., str]


@pytest.fixture
def make_token(private_key: ec.EllipticCurvePrivateKey) -> TokenFactory:
    def _make(
        *,
        sub: str | None = None,
        aud: str = "authenticated",
        iss: str = ISSUER,
        expires_in: int = 3600,
        kid: str | None = KID,
        key: Any = None,
        algorithm: str = "ES256",
        **claims: Any,
    ) -> str:
        now = int(time.time())
        payload = {
            "sub": sub or str(uuid.uuid4()),
            "aud": aud,
            "iss": iss,
            "iat": now,
            "exp": now + expires_in,
            "role": "authenticated",
            "is_anonymous": False,
            **claims,
        }
        headers = {"kid": kid} if kid else {}
        return jwt.encode(payload, key or private_key, algorithm=algorithm, headers=headers)

    return _make


class FakeJwksEndpoint:
    """Stands in for the Supabase JWKS endpoint at urllib's opener level."""

    def __init__(self, jwks: dict[str, Any]) -> None:
        self.jwks = jwks
        self.calls = 0
        self.error: Exception | None = None
        self.raw_body: bytes | None = None
        # Set gate to hold every fetch until the test releases it; entered fires when one waits.
        self.gate: threading.Event | None = None
        self.entered = threading.Event()
        self.handlers: list[tuple[Any, ...]] = []  # what each fetch passed to build_opener

    def build_opener(self, *handlers: Any) -> FakeJwksEndpoint:
        self.handlers.append(handlers)
        return self

    def open(self, request: Any, timeout: float) -> io.BytesIO:
        self.calls += 1
        if self.gate is not None:
            self.entered.set()
            self.gate.wait(timeout=10)
        if self.error is not None:
            raise self.error
        if self.raw_body is not None:
            return io.BytesIO(self.raw_body)
        return io.BytesIO(json.dumps(self.jwks).encode("utf-8"))

    def fail_with_unreachable(self) -> None:
        self.error = urllib.error.URLError("connection refused")


@pytest.fixture
def jwks_endpoint(monkeypatch: pytest.MonkeyPatch, jwks: dict[str, Any]) -> FakeJwksEndpoint:
    endpoint = FakeJwksEndpoint(jwks)
    monkeypatch.setattr(jwt.jwks_client.urllib.request, "build_opener", endpoint.build_opener)
    return endpoint


class FakeClock:
    """Replaces the monotonic clock of the JWKS key cache (tests may mock the clock)."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    import app.auth.jwks

    fake = FakeClock()
    monkeypatch.setattr(app.auth.jwks, "monotonic", fake)
    return fake


class FakeDbConnection:
    """Stands in for a psycopg connection: records queries and answers the usage query."""

    def __init__(self, usage_row: tuple[int, int] | None) -> None:
        self.usage_row = usage_row
        self.queries: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1  # an update's affected rows (the refund of a question)

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> FakeDbConnection:
        self.queries.append((query, params))
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        last_query = self.queries[-1][0]
        if "public.usage_counters" in last_query:  # the select and the upsert
            return self.usage_row
        return ("",)


class FakeConnectionPool:
    """Stands in for psycopg_pool.ConnectionPool; every checkout shares one FakeDbConnection."""

    def __init__(self) -> None:
        self.connection_obj = FakeDbConnection(usage_row=None)
        self.checkouts = 0

    def __call__(self, *_: Any, **__: Any) -> FakeConnectionPool:  # the constructor
        return self

    def open(self, wait: bool = True) -> None:
        pass

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[FakeDbConnection]:
        self.checkouts += 1
        yield self.connection_obj

    def close(self, timeout: float = 0) -> None:
        pass


@pytest.fixture
def fake_pool(monkeypatch: pytest.MonkeyPatch) -> FakeConnectionPool:
    import app.db.pool

    pool = FakeConnectionPool()
    monkeypatch.setattr(app.db.pool, "ConnectionPool", pool)
    return pool


@pytest.fixture
def app(
    settings: Settings, jwks_endpoint: FakeJwksEndpoint, fake_pool: FakeConnectionPool
) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def assert_error_shape(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "request_id", "retry_after"}
    assert error["code"] == code
    assert error["message"]
    assert error["request_id"].startswith("req_")
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert "Traceback" not in response.text
    return error


class SilentServer:
    """A local TCP server that accepts connections and never answers (a 'slow' dependency)."""

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port: int = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._conns: list[socket.socket] = []
        self._thread = threading.Thread(target=self._accept, daemon=True)

    def _accept(self) -> None:
        self._sock.settimeout(0.1)
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self._conns.append(conn)

    @property
    def connections(self) -> int:
        """How many connections the server has accepted so far."""
        return len(self._conns)

    def __enter__(self) -> SilentServer:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        for conn in self._conns:
            conn.close()
        self._sock.close()


@pytest.fixture
def silent_server() -> Iterator[SilentServer]:
    with SilentServer() as server:
        yield server


@pytest.fixture
def closed_port() -> int:
    """A local port with nothing listening (connections are refused)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port
