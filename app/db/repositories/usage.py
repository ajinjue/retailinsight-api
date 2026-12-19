"""Daily usage counters (public.usage_counters), always scoped to the verified user."""

from __future__ import annotations

from datetime import date
from uuid import UUID

import psycopg
from pydantic import BaseModel

# One statement, so concurrent requests can neither lose an increment nor fail on a missing
# row: the first request of the day inserts it, later ones add to it under the row lock.
_INCREMENT_SQL = (
    "insert into public.usage_counters as u (user_id, usage_date, questions, uploads)"
    " values (%s, %s, %s, %s)"
    " on conflict (user_id, usage_date) do update"
    " set questions = u.questions + excluded.questions, uploads = u.uploads + excluded.uploads"
    " returning questions, uploads"
)


class UsageCounts(BaseModel):
    questions: int
    uploads: int


def get_usage_for_day(conn: psycopg.Connection, *, user_id: UUID, usage_date: date) -> UsageCounts:
    row = conn.execute(
        "select questions, uploads from public.usage_counters"
        " where user_id = %s and usage_date = %s",
        (user_id, usage_date),
    ).fetchone()
    if row is None:
        return UsageCounts(questions=0, uploads=0)
    return UsageCounts(questions=row[0], uploads=row[1])


def increment_usage(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    usage_date: date,
    questions: int = 0,
    uploads: int = 0,
) -> UsageCounts:
    """Atomically add to the user's counters for the day and return the new totals."""
    if questions < 0 or uploads < 0 or questions + uploads == 0:
        raise ValueError("increments must be non-negative and not both zero")
    row = conn.execute(_INCREMENT_SQL, (user_id, usage_date, questions, uploads)).fetchone()
    if row is None:  # an upsert with RETURNING always returns its row
        raise RuntimeError("usage upsert returned no row")
    return UsageCounts(questions=row[0], uploads=row[1])


# A question given back after a service failure (TD-066): one statement, never below zero, and
# nothing when the row is gone (the user was removed meanwhile).
_REFUND_QUESTION_SQL = (
    "update public.usage_counters set questions = questions - 1"
    " where user_id = %s and usage_date = %s and questions > 0"
)


def refund_question(conn: psycopg.Connection, *, user_id: UUID, usage_date: date) -> bool:
    """Give back one question counted on usage_date; False when there was none to give back."""
    return conn.execute(_REFUND_QUESTION_SQL, (user_id, usage_date)).rowcount == 1


# The global cap (PRD 14) is a total over every user for the day, so this read alone is not
# scoped to one user; it returns a number only, never another user's row.
_TOTAL_QUESTIONS_SQL = (
    "select coalesce(sum(questions), 0) from public.usage_counters where usage_date = %s"
)


def total_questions_for_day(conn: psycopg.Connection, *, usage_date: date) -> int:
    """Questions counted today across all users (for the global daily cap)."""
    row = conn.execute(_TOTAL_QUESTIONS_SQL, (usage_date,)).fetchone()
    return int(row[0]) if row is not None else 0
