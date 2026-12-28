"""The evaluation's pinned clock (owner decision 2026-12-28: relative periods are the real
calendar, so the evaluation must not change with the date it is run on).

Every item runs on EVAL_TODAY unless it names its own day (questions.yaml "today"), at noon
in the demo's business time zone. scripts/compute_answer_key.py computes the key from the
same days (its own copy of the date, checked equal by tests/eval). No app imports here.

EVAL_TODAY is 1 December 2026, the day after the demo data ends (30 November 2026): last
month is November 2026 and last quarter is Q3 2026, as with the data-anchored rule the key
used before; the last N days end on Dec 1, a day without data.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

EVAL_TODAY = date(2026, 12, 1)
EVAL_ZONE = "America/Toronto"


def noon(day: date) -> datetime:
    """Noon of the day in the evaluation's business time zone, as an aware UTC instant."""
    local = datetime(day.year, day.month, day.day, 12, 0, tzinfo=ZoneInfo(EVAL_ZONE))
    return local.astimezone(UTC)
