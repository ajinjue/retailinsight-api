"""Per-user daily usage: questions asked and files uploaded per UTC day.

Days are UTC calendar days for every user, so a counter resets at 00:00 UTC. The caps
themselves (PRD 14) are enforced by the question and upload endpoints when they exist; this
module owns the counting.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

import psycopg

from app.db.repositories.usage import UsageCounts, get_usage_for_day, increment_usage


def utc_today() -> date:
    return datetime.now(UTC).date()


def usage_today(conn: psycopg.Connection, *, user_id: UUID) -> UsageCounts:
    """Today's counts for the user (zero when nothing has been counted yet)."""
    return get_usage_for_day(conn, user_id=user_id, usage_date=utc_today())


def record_question(conn: psycopg.Connection, *, user_id: UUID) -> UsageCounts:
    """Count one question for today and return today's new totals."""
    return increment_usage(conn, user_id=user_id, usage_date=utc_today(), questions=1)


def record_upload(conn: psycopg.Connection, *, user_id: UUID) -> UsageCounts:
    """Count one upload for today and return today's new totals."""
    return increment_usage(conn, user_id=user_id, usage_date=utc_today(), uploads=1)
