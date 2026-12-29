"""Database health and failure paths.

Fast tests use local sockets only: a refused port (database down) and a server that accepts
but never answers (database slow). Tests marked db need the development database through
TEST_DATABASE_URL and are skipped otherwise.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any

import anyio
import psycopg
import pytest
from fastapi.testclient import TestClient

import app.db.probe
from app.db import Database
from app.db.probe import DB_HEALTH_CACHE_SECONDS, DatabaseProbe
from app.db.repositories.usage import get_usage_for_day, increment_usage
from app.errors import ServiceUnavailableError
from app.factory import create_app
from app.usage import record_question, reserve_upload, usage_today, utc_today
from tests.conftest import (
    FakeClock,
    FakeJwksEndpoint,
    SilentServer,
    TokenFactory,
    assert_error_shape,
    make_settings,
)
from tests.db_cleanup import new_marked_user, remove_test_users

FAST_TIMEOUTS = {"db_pool_timeout_s": 0.5, "db_connect_timeout_s": 2, "db_health_timeout_s": 0.5}


def test_database_unavailable_returns_503(closed_port: int) -> None:
    settings = make_settings(
        database_url=f"postgresql://u:p@127.0.0.1:{closed_port}/db", **FAST_TIMEOUTS
    )
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        started = time.perf_counter()
        response = client.get("/health/db")
        elapsed = time.perf_counter() - started
    error = assert_error_shape(response, 503, "service_unavailable")
    assert error["retry_after"] is None
    assert elapsed < 3


def test_database_slow_returns_503_within_timeout(silent_server: SilentServer) -> None:
    settings = make_settings(
        database_url=f"postgresql://u:p@127.0.0.1:{silent_server.port}/db", **FAST_TIMEOUTS
    )
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        started = time.perf_counter()
        response = client.get("/health/db")
        elapsed = time.perf_counter() - started
    assert_error_shape(response, 503, "service_unavailable")
    assert elapsed < 3


def test_pool_is_lazy_and_closes(closed_port: int) -> None:
    database = Database(
        make_settings(database_url=f"postgresql://u:p@127.0.0.1:{closed_port}/db", **FAST_TIMEOUTS)
    )
    assert database.is_open is False
    with pytest.raises(ServiceUnavailableError), database.connection():
        pass
    assert database.is_open is True
    database.close()
    assert database.is_open is False


def test_me_returns_503_when_database_unavailable(
    closed_port: int, jwks_endpoint: FakeJwksEndpoint, make_token: TokenFactory
) -> None:
    settings = make_settings(
        database_url=f"postgresql://u:p@127.0.0.1:{closed_port}/db", **FAST_TIMEOUTS
    )
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        response = client.get("/api/me", headers={"Authorization": f"Bearer {make_token()}"})
    assert_error_shape(response, 503, "service_unavailable")


# ----- /health/db stays off the shared pool (TD-018) -----


def test_health_db_never_opens_the_shared_pool(closed_port: int) -> None:
    settings = make_settings(
        database_url=f"postgresql://u:p@127.0.0.1:{closed_port}/db", **FAST_TIMEOUTS
    )
    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert_error_shape(client.get("/health/db"), 503, "service_unavailable")
    assert app.state.database.is_open is False


def test_health_db_flood_makes_one_connection(silent_server: SilentServer) -> None:
    # sslmode=disable: libpq makes exactly one TCP connection per attempt.
    url = f"postgresql://u:p@127.0.0.1:{silent_server.port}/db?sslmode=disable"
    app = create_app(make_settings(database_url=url, **FAST_TIMEOUTS))
    with TestClient(app, raise_server_exceptions=False) as client:
        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=20) as pool:
            responses = list(pool.map(lambda _: client.get("/health/db"), range(40)))
        elapsed = time.perf_counter() - started
    for response in responses:
        assert_error_shape(response, 503, "service_unavailable")
    # One slow check in flight answers everyone; nobody waits beyond the 0.5 s health timeout.
    assert silent_server.connections == 1
    assert elapsed < 3
    assert app.state.database.is_open is False


class FakePsycopgConnection:
    """Stands in for a direct psycopg connection (the external driver)."""

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def __enter__(self) -> FakePsycopgConnection:
        return self

    def __exit__(self, *_: object) -> None:
        self.calls.append("close")

    def execute(self, query: str, params: Any = None) -> FakePsycopgConnection:
        self.calls.append(query)
        return self

    def fetchone(self) -> tuple[int]:
        return (1,)


def test_health_db_result_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    connect_kwargs: list[dict[str, Any]] = []

    def fake_connect(conninfo: str, **kwargs: Any) -> FakePsycopgConnection:
        connect_kwargs.append(kwargs)
        calls.append("connect")
        return FakePsycopgConnection(calls)

    monkeypatch.setattr(app.db.probe.psycopg, "connect", fake_connect)
    clock = FakeClock()
    settings = make_settings()
    app_ = create_app(settings)
    app_.state.database_probe = DatabaseProbe(settings, clock=clock)
    with TestClient(app_) as client:
        for _ in range(5):
            response = client.get("/health/db")
            assert response.status_code == 200
            assert response.json() == {"status": "ok", "database": "ok"}
        assert calls.count("connect") == 1
        clock.advance(DB_HEALTH_CACHE_SECONDS + 0.1)
        assert client.get("/health/db").status_code == 200
    assert calls.count("connect") == 2
    assert calls[:4] == [
        "connect",
        "select set_config('statement_timeout', %s, true)",
        "select 1",
        "close",
    ]
    assert connect_kwargs[0]["connect_timeout"] == 2
    assert connect_kwargs[0]["prepare_threshold"] is None
    assert connect_kwargs[0]["tcp_user_timeout"] == 2000
    assert connect_kwargs[0]["keepalives"] == 1
    assert app_.state.database.is_open is False


def test_probe_cancelled_before_its_thread_starts_does_not_stay_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        app.db.probe.psycopg, "connect", lambda *_, **__: FakePsycopgConnection(calls)
    )
    probe = DatabaseProbe(make_settings())

    async def cancelled_request() -> None:
        with anyio.CancelScope() as scope:
            scope.cancel()
            await probe.is_healthy()

    anyio.run(cancelled_request)
    assert calls == []
    # The next request starts a real check instead of waiting on a check that never ran.
    assert anyio.run(probe.is_healthy) is True
    assert calls.count("select 1") == 1


def test_probe_in_flight_serves_only_a_recent_result(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    calls: list[str] = []

    def connect(*_: Any, **__: Any) -> FakePsycopgConnection:
        if calls:  # the first check answers at once, later ones hang until released
            release.wait(timeout=10)
        calls.append("connect")
        return FakePsycopgConnection(calls)

    monkeypatch.setattr(app.db.probe.psycopg, "connect", connect)
    clock = FakeClock()
    probe = DatabaseProbe(make_settings(db_health_timeout_s=0.2), clock=clock)
    assert anyio.run(probe.is_healthy) is True

    clock.advance(DB_HEALTH_CACHE_SECONDS + 1)  # cache expired: a new check starts and hangs
    assert anyio.run(probe.is_healthy) is False  # timed out
    # In flight, and the last "healthy" is too old to vouch for the database now.
    assert anyio.run(probe.is_healthy) is False
    assert calls.count("connect") == 1

    release.set()
    deadline = time.perf_counter() + 5
    while calls.count("close") < 2 and time.perf_counter() < deadline:
        time.sleep(0.01)
    assert anyio.run(probe.is_healthy) is True  # the abandoned check recorded its result
    assert calls.count("connect") == 2


# ----- development database (marker db) -----

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture
def dev_database() -> Iterator[Database]:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    database = Database(make_settings(database_url=TEST_DATABASE_URL, db_statement_timeout_s=0.5))
    yield database
    database.close()


@pytest.mark.db
def test_select_one(dev_database: Database) -> None:
    with dev_database.connection() as conn:
        assert conn.execute("select 1").fetchone() == (1,)


@pytest.mark.db
def test_slow_statement_is_cancelled(dev_database: Database) -> None:
    started = time.perf_counter()
    with pytest.raises(ServiceUnavailableError), dev_database.connection() as conn:
        conn.execute("select pg_sleep(5)")
    assert time.perf_counter() - started < 3


@pytest.mark.db
def test_usage_for_unknown_user_is_zero(dev_database: Database) -> None:
    with dev_database.connection() as conn:
        usage = get_usage_for_day(conn, user_id=uuid.uuid4(), usage_date=date(2026, 1, 1))
    assert (usage.questions, usage.uploads) == (0, 0)


@pytest.fixture
def dev_user(dev_database: Database) -> Iterator[uuid.UUID]:
    """A throwaway marked auth.users row (usage_counters references it). At the end its own
    questions are taken out of ops.daily_question_totals and it is deleted with its counters
    (tests/db_cleanup.py), so the real daily totals are left as they were."""
    with dev_database.connection() as conn:
        user_id = new_marked_user(conn)
    yield user_id
    assert TEST_DATABASE_URL
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as conn:
        remove_test_users(conn, [user_id])


@pytest.mark.db
def test_increment_inserts_then_adds(dev_database: Database, dev_user: uuid.UUID) -> None:
    day = date(2026, 1, 1)
    with dev_database.connection() as conn:
        first = increment_usage(conn, user_id=dev_user, usage_date=day, questions=1)
        second = increment_usage(conn, user_id=dev_user, usage_date=day, questions=2, uploads=1)
        other_day = increment_usage(conn, user_id=dev_user, usage_date=date(2026, 1, 2), uploads=1)
    assert (first.questions, first.uploads) == (1, 0)
    assert (second.questions, second.uploads) == (3, 1)
    assert (other_day.questions, other_day.uploads) == (0, 1)
    with dev_database.connection() as conn:
        stored = get_usage_for_day(conn, user_id=dev_user, usage_date=day)
        stranger = get_usage_for_day(conn, user_id=uuid.uuid4(), usage_date=day)
    assert (stored.questions, stored.uploads) == (3, 1)
    assert (stranger.questions, stranger.uploads) == (0, 0)


@pytest.mark.db
def test_concurrent_increments_are_not_lost(dev_database: Database, dev_user: uuid.UUID) -> None:
    start = threading.Barrier(8)

    def ask(_: int) -> int:
        start.wait(timeout=10)
        with dev_database.connection() as conn:
            return record_question(conn, user_id=dev_user).questions

    with ThreadPoolExecutor(max_workers=8) as pool:
        totals = sorted(pool.map(ask, range(8)))
    # Every request saw a distinct total, and the first one of the day created the row.
    assert totals == list(range(1, 9))
    with dev_database.connection() as conn:
        today = usage_today(conn, user_id=dev_user)
    assert (today.questions, today.uploads) == (8, 0)


@pytest.mark.db
@pytest.mark.parametrize("first_commits", [True, False], ids=["commit", "rollback"])
def test_the_last_upload_place_is_taken_once_across_connections(
    dev_user: uuid.UUID, first_commits: bool
) -> None:
    """TD-022: two connections race for the last place. The second waits on the first's row
    lock; when the first commits it gets None, when the first rolls back it takes the place.

    Its own Database with a 10 s statement timeout: dev_database's 0.5 s would cancel the
    waiting statement while the test still holds the first transaction open.
    """
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    database = Database(make_settings(database_url=TEST_DATABASE_URL, db_statement_timeout_s=10))
    day = utc_today()
    try:
        with database.connection() as conn:
            increment_usage(conn, user_id=dev_user, usage_date=day, uploads=2)
        outcome: list[Any] = []

        def other() -> None:
            try:
                with database.connection() as conn:
                    outcome.append(reserve_upload(conn, user_id=dev_user, day=day, limit=3))
            except ServiceUnavailableError as exc:  # a mapped database failure
                outcome.append(exc)

        thread = threading.Thread(target=other)
        with database.connection() as first:
            assert reserve_upload(first, user_id=dev_user, day=day, limit=3) is not None
            thread.start()
            _wait_until_blocked_on_a_lock(database, thread)
            assert outcome == []  # still waiting on the first, uncommitted reservation
            if not first_commits:
                first.rollback()
        thread.join(timeout=10)
        assert not thread.is_alive()
        taken = outcome[0] if outcome else None
        if first_commits:
            assert outcome == [None]
        else:
            assert taken is not None and not isinstance(taken, Exception), outcome
            assert taken.uploads == 3
        with database.connection() as conn:
            assert usage_today(conn, user_id=dev_user).uploads == 3
    finally:
        database.close()


def _wait_until_blocked_on_a_lock(database: Database, thread: threading.Thread) -> None:
    """Poll pg_stat_activity until the other connection's reservation waits on a lock."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        assert thread.is_alive(), "the second reservation finished without waiting"
        with database.connection() as conn:
            row = conn.execute(
                "select count(*) from pg_stat_activity"
                " where wait_event_type = 'Lock' and query like %s",
                ("%insert into public.usage_counters%",),
            ).fetchone()
        if row is not None and row[0] > 0:
            return
        time.sleep(0.05)
    raise AssertionError("the second reservation never waited on the row lock")


@pytest.mark.db
def test_health_db_against_dev_database() -> None:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    app = create_app(make_settings(database_url=TEST_DATABASE_URL))
    with TestClient(app) as client:
        response = client.get("/health/db")
    assert response.status_code == 200, response.text
    assert app.state.database.is_open is False
