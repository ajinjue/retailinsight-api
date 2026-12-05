"""Repository functions, checked fast with a recording stand-in for the psycopg connection.

The stand-in replaces only the external database driver. It proves each query is scoped by the
verified user_id and fully parameterised; the db-marked tests in test_db.py run the same
functions against the development database.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

import pytest

from app.db.repositories.usage import get_usage_for_day, increment_usage


class RecordingConnection:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.row = row
        self.queries: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, query: str, params: tuple[Any, ...]) -> RecordingConnection:
        self.queries.append((query, params))
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.row


def test_usage_is_scoped_to_user_and_parameterised() -> None:
    user_id = uuid.uuid4()
    conn = RecordingConnection(row=(4, 2))
    usage = get_usage_for_day(conn, user_id=user_id, usage_date=date(2026, 11, 30))  # type: ignore[arg-type]
    assert (usage.questions, usage.uploads) == (4, 2)
    [(query, params)] = conn.queries
    assert "user_id = %s" in query
    assert str(user_id) not in query
    assert params == (user_id, date(2026, 11, 30))


def test_usage_without_row_is_zero() -> None:
    conn = RecordingConnection(row=None)
    usage = get_usage_for_day(conn, user_id=uuid.uuid4(), usage_date=date(2026, 11, 30))  # type: ignore[arg-type]
    assert (usage.questions, usage.uploads) == (0, 0)


def test_increment_is_one_parameterised_upsert_scoped_to_user() -> None:
    user_id = uuid.uuid4()
    conn = RecordingConnection(row=(5, 1))
    usage = increment_usage(conn, user_id=user_id, usage_date=date(2026, 12, 5), questions=1)  # type: ignore[arg-type]
    assert (usage.questions, usage.uploads) == (5, 1)
    [(query, params)] = conn.queries
    assert query.startswith("insert into public.usage_counters")
    assert "on conflict (user_id, usage_date) do update" in query
    assert "u.questions + excluded.questions" in query
    assert "returning questions, uploads" in query
    assert str(user_id) not in query
    assert params == (user_id, date(2026, 12, 5), 1, 0)


@pytest.mark.parametrize(("questions", "uploads"), [(0, 0), (-1, 1), (1, -1)])
def test_increment_rejects_empty_or_negative_increments(questions: int, uploads: int) -> None:
    conn = RecordingConnection(row=(0, 0))
    with pytest.raises(ValueError, match="increments"):
        increment_usage(
            conn,  # type: ignore[arg-type]
            user_id=uuid.uuid4(),
            usage_date=date(2026, 12, 5),
            questions=questions,
            uploads=uploads,
        )
    assert conn.queries == []


def test_increment_without_returned_row_raises() -> None:
    conn = RecordingConnection(row=None)
    with pytest.raises(RuntimeError):
        increment_usage(conn, user_id=uuid.uuid4(), usage_date=date(2026, 12, 5), uploads=1)  # type: ignore[arg-type]
