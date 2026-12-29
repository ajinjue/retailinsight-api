"""Daily caps on created rows on the development database (TD-019, security review step 7.4).

Simultaneous requests: each runs in its own committed transaction (the committed fixture of
tests/test_db_questions.py, which deletes its user and every row afterwards), so the per-user
advisory lock is what keeps them to the cap.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.db.repositories.conversations import create_conversation
from app.db.repositories.daily_rows import created_today, reserve_daily_row
from app.errors import RateLimitedError
from tests.test_db_questions import _together
from tests.test_db_questions import committed as committed  # noqa: F401 - fixture

pytestmark = pytest.mark.db


def test_simultaneous_conversations_stop_exactly_at_the_daily_cap(
    committed: dict[str, Any],
) -> None:
    database, user, new = committed["database"], committed["user"], committed["new"]
    with database.connection() as conn:
        before = created_today(conn, user_id=user, kind="conversations")  # the fixture's one
    cap = before + 2

    def start(_: int) -> Any:
        with database.connection() as conn:
            reserve_daily_row(conn, user_id=user, kind="conversations", cap=cap)
            return create_conversation(
                conn, user_id=user, dataset_id=new.dataset_id, is_guest=False
            )

    results = _together(5, start)
    assert sum(isinstance(r, RateLimitedError) for r in results) == 3
    with database.connection() as conn:
        assert created_today(conn, user_id=user, kind="conversations") == cap


def test_the_run_count_reads_only_todays_rows_of_the_user(committed: dict[str, Any]) -> None:
    database, user = committed["database"], committed["user"]
    with database.connection() as conn:
        assert created_today(conn, user_id=user, kind="runs") == 0
        with pytest.raises(RateLimitedError):
            reserve_daily_row(conn, user_id=user, kind="runs", cap=0)
