"""Database health and failure paths.

Fast tests use local sockets only: a refused port (database down) and a server that accepts
but never answers (database slow). Tests marked db need the development database through
TEST_DATABASE_URL and are skipped otherwise.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.db import Database
from app.db.repositories.usage import get_usage_for_day
from app.errors import ServiceUnavailableError
from app.factory import create_app
from tests.conftest import SilentServer, assert_error_shape, make_settings

FAST_TIMEOUTS = {"db_pool_timeout_s": 0.5, "db_connect_timeout_s": 2}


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
