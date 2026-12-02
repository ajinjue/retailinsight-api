"""Daily usage counters (public.usage_counters), always scoped to the verified user."""

from __future__ import annotations

from datetime import date
from uuid import UUID

import psycopg
from pydantic import BaseModel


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
