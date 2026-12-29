"""Committed db-test users that leave the real daily question totals as they found them.

Since migration 012 (TD-105) ops.daily_question_totals keeps every question counted on a day,
also after its user is deleted. Tests that must commit questions (simultaneous claims from
several connections) would otherwise raise the development database's real totals for good.
They create marked users (new_marked_user) and remove them with remove_test_users, which in one
transaction under the global question lock subtracts, per day, exactly those users' own counter
rows from the totals (the guests' part only for anonymous ones; never below 0) and then deletes
the users (their rows cascade).

After an interrupted run, remove what is left (only marked users are touched):

    uv run --env-file .env python -m tests.db_cleanup
"""

from __future__ import annotations

import os
import sys
import uuid

import psycopg

from app.db.repositories.messages import LOCK_GLOBAL_SQL, LOCK_TIMEOUT_SQL

# Marked test accounts: an address no real user can have (RFC 2606 reserves .invalid).
EMAIL_PREFIX = "db-test+"
EMAIL_DOMAIN = "@example.invalid"
_MARKED_SQL = (
    "select id from auth.users where email like 'db-test+%%@example.invalid' order by created_at"
)
# Only marked users ever count: an unmarked id is dropped before anything is read or changed.
_MARKED_IDS_SQL = (
    "select id from auth.users where id = any(%s) and email like 'db-test+%%@example.invalid'"
)
# Locked in the order a refund takes its rows (the question, then the counter, then the
# totals), so a refund still running for one of these users either commits before the sums are
# read or waits and then finds nothing: no double subtraction and no lock cycle.
_LOCK_MESSAGES_SQL = "select 1 from public.messages where user_id = any(%s) order by id for update"
_LOCK_COUNTERS_SQL = (
    "select 1 from public.usage_counters where user_id = any(%s)"
    " order by user_id, usage_date for update"
)
# Each day's own questions of these users, and the guests' part, as the trigger counted them.
_SUBTRACT_SQL = (
    "update ops.daily_question_totals t"
    " set questions = greatest(t.questions - s.questions, 0),"
    " guest_questions = greatest(t.guest_questions - s.guest_questions, 0)"
    " from (select c.usage_date, sum(c.questions) as questions,"
    " coalesce(sum(c.questions) filter (where u.is_anonymous), 0) as guest_questions"
    " from public.usage_counters c join auth.users u on u.id = c.user_id"
    " where c.user_id = any(%s) group by c.usage_date) s"
    " where t.day = s.usage_date"
)
_OWN_QUESTIONS_SQL = (
    "select coalesce(sum(questions), 0) from public.usage_counters where user_id = any(%s)"
)
_DELETE_SQL = (
    "delete from auth.users where id = any(%s) and email like 'db-test+%%@example.invalid'"
)
# What the claim statement compares the caps with today: the greater of the stored total and
# the live sum (the safety net), for all questions and for the guests' part.
_COUNTED_TODAY_SQL = (
    "with t as (select (now() at time zone 'UTC')::date as day)"
    " select greatest(coalesce(d.questions, 0), (select coalesce(sum(u.questions), 0)"
    " from public.usage_counters u where u.usage_date = t.day)),"
    " greatest(coalesce(d.guest_questions, 0), (select coalesce(sum(u.questions), 0)"
    " from public.usage_counters u join auth.users g on g.id = u.user_id"
    " where u.usage_date = t.day and g.is_anonymous))"
    " from t left join ops.daily_question_totals d on d.day = t.day"
)


def new_marked_user(conn: psycopg.Connection, *, anonymous: bool = False) -> uuid.UUID:
    """An auth.users row that remove_test_users (and the recovery command) can find."""
    user_id = uuid.uuid4()
    conn.execute(
        "insert into auth.users (id, is_anonymous, email) values (%s, %s, %s)",
        (user_id, anonymous, f"{EMAIL_PREFIX}{user_id}{EMAIL_DOMAIN}"),
    )
    return user_id


def counted_today(conn: psycopg.Connection) -> tuple[int, int]:
    """(all questions, guests' questions) today, as the claim statement compares its caps."""
    row = conn.execute(_COUNTED_TODAY_SQL).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def remove_test_users(conn: psycopg.Connection, users: list[uuid.UUID]) -> tuple[int, int]:
    """Take these marked users' own questions out of the daily totals and delete them, in one
    transaction (conn must not be in autocommit). Returns (users deleted, questions removed)."""
    if not users:
        return 0, 0
    with conn.transaction():
        conn.execute(LOCK_TIMEOUT_SQL, ("5000ms",))
        conn.execute(LOCK_GLOBAL_SQL)  # no claim counts while the totals are corrected
        users = [r[0] for r in conn.execute(_MARKED_IDS_SQL, (users,)).fetchall()]
        conn.execute(_LOCK_MESSAGES_SQL, (users,))
        conn.execute(_LOCK_COUNTERS_SQL, (users,))
        row = conn.execute(_OWN_QUESTIONS_SQL, (users,)).fetchone()
        questions = int(row[0]) if row is not None else 0
        conn.execute(_SUBTRACT_SQL, (users,))
        deleted = conn.execute(_DELETE_SQL, (users,)).rowcount
    return deleted, questions


def main() -> int:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        sys.stderr.write("TEST_DATABASE_URL is not set (see the module docstring)\n")
        return 2
    with psycopg.connect(url, prepare_threshold=None, connect_timeout=10) as conn:
        users = [r[0] for r in conn.execute(_MARKED_SQL).fetchall()]
        conn.commit()
        deleted, questions = remove_test_users(conn, users)
    sys.stdout.write(
        f"marked test users removed: {deleted};"
        f" their questions taken out of the totals: {questions}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
