"""/health/purge (TD-102, security review step 7.4 B-L7): the hourly guest purge's health for
a free uptime monitor. The direct psycopg connection (the external driver) is faked."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

import app.db.probe
from app.db.probe import (
    _PURGE_HEALTH_SQL,
    PURGE_CACHE_SECONDS,
    PURGE_MAX_AGE_SECONDS,
    PurgeProbe,
    purge_ok,
)
from app.factory import create_app
from tests.conftest import FakeClock, assert_error_shape, make_settings

HEALTHY = (True, 600.0, 0, 0)


@pytest.mark.parametrize(
    ("row", "ok"),
    [
        (HEALTHY, True),
        # One failed hourly run, then a success: judged by the last success only.
        ((True, 60.0, 0, 0), True),
        ((True, PURGE_MAX_AGE_SECONDS - 1.0, 0, 0), True),
        ((True, float(PURGE_MAX_AGE_SECONDS), 0, 0), False),  # two runs missed
        ((False, 600.0, 0, 0), False),  # job inactive
        ((None, None, 0, 0), False),  # job missing
        ((True, None, 0, 0), False),  # never succeeded
        ((True, 600.0, 1, 0), False),  # overdue guests
        ((True, 600.0, 0, 1), False),  # a demo owner older than 48 h was skipped
        (None, False),
    ],
)
def test_purge_ok(row: Any, ok: bool) -> None:
    assert purge_ok(row) is ok


class FakePurgeConnection:
    def __init__(self, world: Purge) -> None:
        self.world = world

    def __enter__(self) -> FakePurgeConnection:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, query: str, params: Any = None) -> FakePurgeConnection:
        self.world.queries.append(query)
        return self

    def fetchone(self) -> Any:
        return self.world.row


class Purge:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.row: Any = HEALTHY
        self.connects = 0
        self.queries: list[str] = []
        self.error: Exception | None = None
        monkeypatch.setattr(app.db.probe.psycopg, "connect", self.connect)

    def connect(self, conninfo: str, **kwargs: Any) -> FakePurgeConnection:
        self.connects += 1
        assert kwargs["connect_timeout"] == 2 and kwargs["prepare_threshold"] is None
        if self.error is not None:
            raise self.error
        return FakePurgeConnection(self)


@pytest.fixture
def purge(monkeypatch: pytest.MonkeyPatch) -> Purge:
    return Purge(monkeypatch)


def client_with(clock: FakeClock) -> TestClient:
    settings = make_settings()
    application = create_app(settings)
    application.state.purge_probe = PurgeProbe(settings, clock=clock)
    return TestClient(application)


def test_get_and_head_answer_ok_without_a_token(purge: Purge) -> None:
    with client_with(FakeClock()) as client:
        response = client.get("/health/purge")
        head = client.head("/health/purge")
    assert response.status_code == 200 and response.json() == {"status": "ok", "purge": "ok"}
    assert head.status_code == 200 and head.content == b""
    assert _PURGE_HEALTH_SQL in purge.queries


@pytest.mark.parametrize("problem", ["unhealthy row", "database unreachable"])
def test_a_broken_purge_is_503_with_no_details(purge: Purge, problem: str) -> None:
    if problem == "unhealthy row":
        purge.row = (True, 600.0, 3, 0)
    else:
        purge.error = psycopg.OperationalError("unreachable")
    with client_with(FakeClock()) as client:
        response = client.get("/health/purge")
        head = client.head("/health/purge")
    body = assert_error_shape(response, 503, "service_unavailable")
    assert "3" not in body["message"]
    assert head.status_code == 503


def test_a_flood_reaches_the_database_once_a_minute(purge: Purge) -> None:
    clock = FakeClock()
    with client_with(clock) as client:
        with ThreadPoolExecutor(max_workers=8) as pool:
            codes = list(pool.map(lambda _: client.get("/health/purge").status_code, range(40)))
        assert set(codes) <= {200, 503} and purge.connects == 1
        clock.advance(PURGE_CACHE_SECONDS - 1)
        assert client.get("/health/purge").status_code == 200
        assert purge.connects == 1
        # The next check after the cache sees the purge recover or break.
        purge.row = (True, 600.0, 0, 2)
        clock.advance(2)
        assert client.get("/health/purge").status_code == 503
    assert purge.connects == 2
