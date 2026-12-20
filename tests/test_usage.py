"""Daily usage counting (app/usage) and GET /api/me's real counts (TD-013).

The clock is mocked so "today" is a fixed UTC day; the database driver is the conftest
stand-in. test_db.py runs the same code against the development database (marker db).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo

import pytest
from fastapi.testclient import TestClient

import app.usage.counters
from app.usage import record_question, refund_upload, reserve_upload, usage_today, utc_today
from tests.conftest import FakeConnectionPool, FakeDbConnection, TokenFactory


class FixedClock:
    """datetime stand-in whose now() is 00:30 UTC on 6 December 2026."""

    instant = datetime(2026, 12, 6, 0, 30, tzinfo=UTC)

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:
        return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)


@pytest.fixture
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.usage.counters, "datetime", FixedClock)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.usefixtures("fixed_clock")
def test_today_is_the_utc_calendar_day() -> None:
    # 00:30 UTC on the 6th is still the 5th in New York: the counter day is the UTC one.
    assert FixedClock.now(timezone(timedelta(hours=-5))).date() == date(2026, 12, 5)
    assert utc_today() == date(2026, 12, 6)


@pytest.mark.usefixtures("fixed_clock")
def test_record_question_increments_today() -> None:
    user_id = uuid.uuid4()
    conn = FakeDbConnection(usage_row=(3, 1))
    record_question(conn, user_id=user_id)  # type: ignore[arg-type]
    assert [params for _, params in conn.queries] == [(user_id, date(2026, 12, 6), 1, 0)]


def test_an_upload_is_reserved_only_below_the_limit_and_refunded_that_day() -> None:
    user_id, day = uuid.uuid4(), date(2026, 12, 5)
    conn = FakeDbConnection(usage_row=(3, 2))
    counts = reserve_upload(conn, user_id=user_id, day=day, limit=10)  # type: ignore[arg-type]
    assert counts is not None and counts.uploads == 2
    reserve_sql, params = conn.queries[-1]
    assert params == {"user_id": user_id, "usage_date": day, "limit": 10}
    assert "u.uploads < %(limit)s" in reserve_sql and "%(limit)s > 0" in reserve_sql
    conn.usage_row = None  # at the limit the statement returns no row
    assert reserve_upload(conn, user_id=user_id, day=day, limit=10) is None  # type: ignore[arg-type]
    refund_upload(conn, user_id=user_id, day=day)  # type: ignore[arg-type]
    refund_sql, refunded = conn.queries[-1]
    assert refunded == (user_id, day)
    assert "user_id = %s" in refund_sql and "uploads > 0" in refund_sql


@pytest.mark.usefixtures("fixed_clock")
def test_usage_today_reads_today_for_the_user() -> None:
    user_id = uuid.uuid4()
    conn = FakeDbConnection(usage_row=(7, 2))
    counts = usage_today(conn, user_id=user_id)  # type: ignore[arg-type]
    assert (counts.questions, counts.uploads) == (7, 2)
    assert conn.queries[-1][1] == (user_id, date(2026, 12, 6))


@pytest.mark.usefixtures("fixed_clock")
def test_me_returns_todays_real_counts(
    client: TestClient, fake_pool: FakeConnectionPool, make_token: TokenFactory
) -> None:
    user_id = uuid.uuid4()
    fake_pool.connection_obj.usage_row = (4, 2)
    response = client.get("/api/me", headers=bearer(make_token(sub=str(user_id))))
    assert response.status_code == 200, response.text
    assert response.json()["usage"] == {
        "questions_used": 4,
        "questions_limit": 30,
        "uploads_used": 2,
        "uploads_limit": 10,
    }
    usage_queries = [
        (query, params)
        for query, params in fake_pool.connection_obj.queries
        if "usage_counters" in query
    ]
    assert usage_queries == [(usage_queries[0][0], (user_id, date(2026, 12, 6)))]
    assert "user_id = %s" in usage_queries[0][0]


def test_me_guest_gets_own_question_count(
    client: TestClient, fake_pool: FakeConnectionPool, make_token: TokenFactory
) -> None:
    fake_pool.connection_obj.usage_row = (9, 0)
    response = client.get("/api/me", headers=bearer(make_token(is_anonymous=True, email="")))
    assert response.json()["usage"] == {
        "questions_used": 9,
        "questions_limit": 15,
        "uploads_used": 0,
        "uploads_limit": 0,
    }


def test_utc_day_of_a_claim_time_is_the_utc_calendar_day() -> None:
    from app.usage import utc_day

    late = datetime(2026, 12, 5, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
    assert utc_day(late) == date(2026, 12, 6)


@pytest.mark.usefixtures("fixed_clock")
def test_record_question_on_a_given_day_and_refund_that_day() -> None:
    from app.usage import refund_question

    user_id, day = uuid.uuid4(), date(2026, 12, 5)
    conn = FakeDbConnection(usage_row=(3, 1))
    record_question(conn, user_id=user_id, day=day)  # type: ignore[arg-type]
    refund_question(conn, user_id=user_id, day=day)  # type: ignore[arg-type]
    (_, counted), (refund_sql, refunded) = conn.queries
    assert counted == (user_id, day, 1, 0) and refunded == (user_id, day)
    assert "user_id = %s" in refund_sql and "questions > 0" in refund_sql
