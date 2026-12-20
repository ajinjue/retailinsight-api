"""Per-user daily usage: questions asked and files uploaded per UTC day.

Days are UTC calendar days for every user, so a counter resets at 00:00 UTC. The caps
themselves (PRD 14) are enforced by the endpoints (uploads: app/api/datasets.py); this module
owns the counting. An upload is reserved only below the cap, so the count never passes it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

import psycopg
from psycopg import errors as pg_errors

from app.db.repositories.usage import (
    UsageCounts,
    get_usage_for_day,
    increment_usage,
)
from app.db.repositories.usage import refund_question as _refund_question
from app.db.repositories.usage import refund_upload as _refund_upload
from app.db.repositories.usage import reserve_upload as _reserve_upload
from app.errors import UnauthorizedError


def utc_today() -> date:
    return datetime.now(UTC).date()


def usage_today(conn: psycopg.Connection, *, user_id: UUID) -> UsageCounts:
    """Today's counts for the user (zero when nothing has been counted yet)."""
    return get_usage_for_day(conn, user_id=user_id, usage_date=utc_today())


def utc_day(moment: datetime) -> date:
    """The UTC calendar day of a database timestamp (a question's claim time)."""
    return moment.astimezone(UTC).date()


def _increment(
    conn: psycopg.Connection,
    user_id: UUID,
    *,
    questions: int,
    uploads: int,
    day: date | None = None,
) -> UsageCounts:
    try:
        return increment_usage(
            conn,
            user_id=user_id,
            usage_date=day or utc_today(),
            questions=questions,
            uploads=uploads,
        )
    except pg_errors.ForeignKeyViolation as exc:
        # The account no longer exists (for example a guest removed by the 48-hour purge
        # while their token is still valid): sign in again (TD-020).
        raise UnauthorizedError from exc


def record_question(
    conn: psycopg.Connection, *, user_id: UUID, day: date | None = None
) -> UsageCounts:
    """Count one question for day (default today) and return that day's new totals."""
    return _increment(conn, user_id, questions=1, uploads=0, day=day)


def refund_question(conn: psycopg.Connection, *, user_id: UUID, day: date) -> bool:
    """Give back one question counted on day (TD-066); never below zero."""
    return _refund_question(conn, user_id=user_id, usage_date=day)


def reserve_upload(
    conn: psycopg.Connection, *, user_id: UUID, day: date, limit: int
) -> UsageCounts | None:
    """Count one upload on day unless that day's count has reached limit (TD-022).

    Returns the day's new totals, or None at the limit (nothing is counted then).
    """
    try:
        return _reserve_upload(conn, user_id=user_id, usage_date=day, limit=limit)
    except pg_errors.ForeignKeyViolation as exc:
        raise UnauthorizedError from exc  # the account no longer exists (TD-020)


def refund_upload(conn: psycopg.Connection, *, user_id: UUID, day: date) -> bool:
    """Give back one upload counted on day (TD-022); never below zero."""
    return _refund_upload(conn, user_id=user_id, usage_date=day)
