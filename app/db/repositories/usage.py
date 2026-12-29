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


# An upload is counted only while the day's count is below the limit (TD-022), in one
# statement so concurrent uploads cannot both take the last place: the first upload of the day
# inserts the row (nothing when the limit is 0), later ones add to it under the row lock, and
# at the limit the conflict's WHERE is false, so nothing is written and no row is returned.
_RESERVE_UPLOAD_SQL = (
    "insert into public.usage_counters as u (user_id, usage_date, questions, uploads)"
    " select %(user_id)s, %(usage_date)s, 0, 1 where %(limit)s > 0"
    " on conflict (user_id, usage_date) do update set uploads = u.uploads + 1"
    " where u.uploads < %(limit)s"
    " returning questions, uploads"
)


def reserve_upload(
    conn: psycopg.Connection, *, user_id: UUID, usage_date: date, limit: int
) -> UsageCounts | None:
    """Count one upload unless the day's count has reached limit; None when it has."""
    row = conn.execute(
        _RESERVE_UPLOAD_SQL, {"user_id": user_id, "usage_date": usage_date, "limit": limit}
    ).fetchone()
    return None if row is None else UsageCounts(questions=row[0], uploads=row[1])


# An upload given back after it failed for a size limit or a service reason (TD-022): one
# statement, never below zero, and nothing when the row is gone.
_REFUND_UPLOAD_SQL = (
    "update public.usage_counters set uploads = uploads - 1"
    " where user_id = %s and usage_date = %s and uploads > 0"
)


def refund_upload(conn: psycopg.Connection, *, user_id: UUID, usage_date: date) -> bool:
    """Give back one upload counted on usage_date; False when there was none to give back."""
    return conn.execute(_REFUND_UPLOAD_SQL, (user_id, usage_date)).rowcount == 1


# A question given back after a service failure (TD-066): one statement, never below zero, and
# nothing when the row is gone (the user was removed meanwhile). Migration 012's trigger lowers
# the day's ops.daily_question_totals by the same 1 in this statement (TD-105).
_REFUND_QUESTION_SQL = (
    "update public.usage_counters set questions = questions - 1"
    " where user_id = %s and usage_date = %s and questions > 0"
)


def refund_question(conn: psycopg.Connection, *, user_id: UUID, usage_date: date) -> bool:
    """Give back one question counted on usage_date; False when there was none to give back."""
    return conn.execute(_REFUND_QUESTION_SQL, (user_id, usage_date)).rowcount == 1


# The global cap and the guests' share (PRD 14) are totals over every user for the day, kept in
# ops.daily_question_totals (migration 012, TD-105): deleting users never lowers them. This read
# returns two numbers only, never another user's row.
_DAILY_TOTALS_SQL = (
    "select questions, guest_questions from ops.daily_question_totals where day = %s"
)


class DailyTotals(BaseModel):
    questions: int
    guest_questions: int


def daily_question_totals(conn: psycopg.Connection, *, usage_date: date) -> DailyTotals:
    """Questions counted on usage_date across all users, and the guests' part of them."""
    row = conn.execute(_DAILY_TOTALS_SQL, (usage_date,)).fetchone()
    if row is None:
        return DailyTotals(questions=0, guest_questions=0)
    return DailyTotals(questions=row[0], guest_questions=row[1])
