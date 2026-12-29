"""Daily caps on the rows a user creates: analysis runs (POST analyze) and conversations
(TD-019, security review step 7.4 B-M3).

A per-minute limit alone does not stop the database filling (20 a minute is 28,800 rows a day),
so each user may create at most a set number per UTC day, counted from the rows that exist.
Counting and inserting run in one transaction under a per-user advisory lock, so parallel
requests cannot pass the cap. No migration: the counts use the existing indexes
(analysis_runs (user_id, created_at); conversations by user).

Runs from questions count too (their own cap is the question cap); deleting a conversation
lowers today's count, which is churn, not growth. Users cannot delete runs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

import psycopg

from app.errors import RateLimitedError

Kind = Literal["runs", "conversations"]

LOCK_ROWS_SQL = (
    "select pg_advisory_xact_lock(hashtextextended('retailinsight:rows:' || %s::text, 0))"
)
# Literal statements (no string building): rows created since midnight UTC.
_RUNS_TODAY_SQL = (
    "select count(*) from public.analysis_runs where user_id = %s"
    " and created_at >= ((now() at time zone 'UTC')::date::timestamp at time zone 'UTC')"
)
_CONVERSATIONS_TODAY_SQL = (
    "select count(*) from public.conversations where user_id = %s"
    " and created_at >= ((now() at time zone 'UTC')::date::timestamp at time zone 'UTC')"
)
_COUNT_SQL: dict[Kind, str] = {"runs": _RUNS_TODAY_SQL, "conversations": _CONVERSATIONS_TODAY_SQL}
_WHAT: dict[Kind, str] = {"runs": "analyses", "conversations": "conversations"}


def seconds_to_utc_midnight(now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((midnight - now).total_seconds()))


def created_today(conn: psycopg.Connection, *, user_id: UUID, kind: Kind) -> int:
    row = conn.execute(_COUNT_SQL[kind], (user_id,)).fetchone()
    return int(row[0]) if row is not None else 0


def reserve_daily_row(conn: psycopg.Connection, *, user_id: UUID, kind: Kind, cap: int) -> None:
    """Take the user's rows lock for this transaction and refuse (429 rate_limited) when the
    user already created cap rows of this kind today; insert the row in the same transaction."""
    conn.execute(LOCK_ROWS_SQL, (user_id,))
    check_daily_rows(conn, user_id=user_id, kind=kind, cap=cap)


def check_daily_rows(conn: psycopg.Connection, *, user_id: UUID, kind: Kind, cap: int) -> None:
    """Refuse (429 rate_limited, Retry-After until midnight UTC) at the daily cap."""
    if created_today(conn, user_id=user_id, kind=kind) >= cap:
        raise RateLimitedError(
            f"You've reached today's limit for new {_WHAT[kind]}. It resets at midnight UTC.",
            retry_after=seconds_to_utc_midnight(),
        )
