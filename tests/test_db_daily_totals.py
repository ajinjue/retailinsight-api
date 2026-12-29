"""Migration 012 (TD-105, TD-106): daily question totals that deleting users never lowers, and
is_guest() failing closed. Runs on the development database (marker db).

Most tests run in one transaction that is always rolled back (the conn fixture), so whatever
they count, purge or delete leaves no trace in the real totals. The simultaneous tests need
committed rows: they use marked users that tests/db_cleanup.py takes back out of the totals
before deleting them. Read today's ops.daily_question_totals row before and after a run: it must
be unchanged (nobody should use the dev site meanwhile).

Skips with a clear message until 012 is applied; run it right after applying 012
(docs/lovable/td-105-daily-totals.md).
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

import psycopg
import pytest
from psycopg import errors as pg_errors
from psycopg import sql

from app.db.repositories.messages import (
    CountedClaim,
    NewQuestion,
    QuestionCaps,
    claim_question,
    fail_question,
)
from app.db.repositories.usage import (
    DailyTotals,
    daily_question_totals,
    increment_usage,
    refund_question,
)
from app.errors import AppError, GlobalLimitError
from app.questions.slots import SlotPool
from app.questions.store import DbQuestionStore, QuestionRequest
from app.usage import record_question, refund_upload, reserve_upload
from tests.db_cleanup import counted_today, new_marked_user, remove_test_users
from tests.test_db_datasets import TEST_DATABASE_URL, new_user
from tests.test_db_datasets import conn as conn  # noqa: F401 - fixture
from tests.test_db_questions import committed as committed  # noqa: F401 - fixture
from tests.test_db_questions import setup

pytestmark = pytest.mark.db

SKIP_012 = (
    "migration 012 (ops.daily_question_totals) is not applied to this database; apply it "
    "through Lovable (docs/lovable/td-105-daily-totals.md)"
)
TRIGGERS = ("trg_uc_question_totals_insert", "trg_uc_question_totals_update")
BIG = 10**9


@pytest.fixture(autouse=True)
def migration_012() -> None:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, connect_timeout=5) as c:
        row = c.execute("select to_regclass('ops.daily_question_totals') is not null").fetchone()
    if row is None or not row[0]:
        pytest.skip(SKIP_012)


def db_today(conn: psycopg.Connection) -> dt.date:
    row = conn.execute("select (now() at time zone 'UTC')::date").fetchone()
    assert row is not None and isinstance(row[0], dt.date)
    return row[0]


def stored(conn: psycopg.Connection, day: dt.date | None = None) -> DailyTotals:
    return daily_question_totals(conn, usage_date=day or db_today(conn))


def live_sums(conn: psycopg.Connection) -> tuple[int, int]:
    """Today's sums over usage_counters (what the purge lowers)."""
    row = conn.execute(
        "select coalesce(sum(u.questions), 0),"
        " coalesce(sum(u.questions) filter (where g.is_anonymous), 0)"
        " from public.usage_counters u join auth.users g on g.id = u.user_id"
        " where u.usage_date = (now() at time zone 'UTC')::date"
    ).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def set_stored(conn: psycopg.Connection, questions: int, guests: int) -> None:
    """Only inside the rolled-back test transaction."""
    conn.execute(
        "insert into ops.daily_question_totals (day, questions, guest_questions)"
        " values ((now() at time zone 'UTC')::date, %s, %s)"
        " on conflict (day) do update set questions = excluded.questions,"
        " guest_questions = excluded.guest_questions",
        (questions, guests),
    )


def claim(
    conn: psycopg.Connection,
    user: uuid.UUID,
    cid: uuid.UUID,
    caps: QuestionCaps,
    cmid: uuid.UUID | None = None,
) -> CountedClaim:
    return claim_question(
        conn,
        user_id=user,
        question=NewQuestion(cid, cmid or uuid.uuid4(), "q?"),
        reclaim=None,
        caps=caps,
    )


# ----- the objects -----


def test_the_totals_are_closed_to_browser_roles(conn: psycopg.Connection) -> None:
    rls = conn.execute(
        "select relrowsecurity from pg_class where oid = 'ops.daily_question_totals'::regclass"
    ).fetchone()
    assert rls == (True,)
    policies = conn.execute(
        "select count(*) from pg_policies where schemaname = 'ops'"
        " and tablename = 'daily_question_totals'"
    ).fetchone()
    assert policies == (0,)
    every = "select, insert, update, delete, truncate, references, trigger"
    for role in ("anon", "authenticated", "service_role"):
        held = conn.execute(
            "select has_table_privilege(%s, 'ops.daily_question_totals', %s),"
            " has_function_privilege(%s, 'ops.add_question_totals()', 'execute')",
            (role, every, role),
        ).fetchone()
        assert held == (False, False), role
    # Control: the owner's role (the API's) reads and writes it.
    owner = conn.execute(
        "select has_table_privilege(current_user, 'ops.daily_question_totals',"
        " 'select, insert, update')"
    ).fetchone()
    assert owner == (True,)
    fn = conn.execute(
        "select prosecdef, proconfig from pg_proc"
        " where oid = 'ops.add_question_totals()'::regprocedure"
    ).fetchone()
    assert fn == (False, ['search_path=""'])


def test_the_foreign_key_check_fires_before_the_totals_trigger(conn: psycopg.Connection) -> None:
    rows = conn.execute(
        "select tgname, tgenabled from pg_trigger"
        " where tgrelid = 'public.usage_counters'::regclass order by tgname"
    ).fetchall()
    names = [str(r[0]) for r in rows]
    enabled = {str(r[0]): str(r[1]) for r in rows}
    assert all(enabled.get(t) == "O" for t in TRIGGERS), enabled
    foreign_keys = [n for n in names if n.startswith("RI_ConstraintTrigger")]
    assert foreign_keys, names
    first_totals = min(names.index(t) for t in TRIGGERS)
    assert max(names.index(n) for n in foreign_keys) < first_totals
    # A counter for a user who does not exist fails on the foreign key (23503), not in the
    # trigger's strict user lookup (P0002), and counts nothing.
    before = stored(conn)
    conn.execute("savepoint missing_user")
    with pytest.raises(pg_errors.ForeignKeyViolation):
        increment_usage(conn, user_id=uuid.uuid4(), usage_date=db_today(conn), questions=1)
    conn.execute("rollback to savepoint missing_user")
    assert stored(conn) == before
    # Control: an existing user's question is counted.
    record_question(conn, user_id=new_user(conn), day=db_today(conn))
    assert stored(conn).questions == before.questions + 1


# ----- counting -----


def test_a_claim_adds_one_to_each_total_it_counts(conn: psycopg.Connection) -> None:
    caps = QuestionCaps(user=30, total=BIG)
    before = stored(conn)
    registered, _new, rcid = setup(conn)
    assert claim(conn, registered, rcid, caps).claim is not None
    assert stored(conn) == DailyTotals(
        questions=before.questions + 1, guest_questions=before.guest_questions
    )
    guest, _new2, gcid = setup(conn, demo=True)
    assert claim(conn, guest, gcid, QuestionCaps(user=15, total=BIG, guests=BIG)).claim
    assert stored(conn) == DailyTotals(
        questions=before.questions + 2, guest_questions=before.guest_questions + 1
    )


def test_refused_and_repeated_claims_change_no_total(conn: psycopg.Connection) -> None:
    guest, _new, cid = setup(conn, demo=True)
    cmid = uuid.uuid4()
    first = claim(conn, guest, cid, QuestionCaps(user=15, total=BIG, guests=BIG), cmid)
    assert first.claim is not None
    after_first = stored(conn)
    total, guests = counted_today(conn)
    refusals: list[tuple[QuestionCaps, Literal["user", "global"]]] = [
        (QuestionCaps(user=1, total=BIG, guests=BIG), "user"),
        (QuestionCaps(user=15, total=total, guests=BIG), "global"),
        (QuestionCaps(user=15, total=BIG, guests=guests), "global"),
    ]
    for caps, refused in refusals:
        assert claim(conn, guest, cid, caps) == CountedClaim(None, refused), caps
        assert stored(conn) == after_first, caps
    # The same client_message_id again (a repeat while it runs): nothing new is counted.
    assert claim(conn, guest, cid, QuestionCaps(user=15, total=BIG, guests=BIG), cmid) == (
        CountedClaim(None)
    )
    assert stored(conn) == after_first


def test_uploads_never_touch_the_totals(conn: psycopg.Connection) -> None:
    user = new_user(conn)
    day = db_today(conn)
    before = stored(conn)
    assert reserve_upload(conn, user_id=user, day=day, limit=5) is not None  # insert path
    assert reserve_upload(conn, user_id=user, day=day, limit=5) is not None  # update path
    assert refund_upload(conn, user_id=user, day=day)
    assert stored(conn) == before
    record_question(conn, user_id=user, day=day)  # control: a question is counted
    assert stored(conn).questions == before.questions + 1


# ----- deleting users (TD-105) -----


def test_purging_a_guest_and_deleting_a_user_reopen_neither_cap(conn: psycopg.Connection) -> None:
    """The guest purge and an account deletion during the day: the live sums drop, the stored
    totals do not, and both caps stay closed."""
    guest, _new, gcid = setup(conn, demo=True)
    registered, _new2, rcid = setup(conn)
    conn.execute(
        "update auth.users set created_at = now() - interval '72 hours' where id = %s", (guest,)
    )
    total, guests = counted_today(conn)
    global_caps = QuestionCaps(user=30, total=total + 2)
    share_caps = QuestionCaps(user=15, total=BIG, guests=guests + 1)
    assert claim(conn, guest, gcid, share_caps).claim is not None  # the guests' last place
    assert claim(conn, registered, rcid, global_caps).claim is not None  # the global last place
    full = stored(conn)
    live_full = live_sums(conn)

    conn.execute("select ops.purge_guest_users()")  # deletes the guest (older than 48 hours)
    conn.execute("delete from auth.users where id = %s", (registered,))
    gone = conn.execute(
        "select count(*) from auth.users where id = any(%s)", ([guest, registered],)
    ).fetchone()
    assert gone == (0,)
    live_after = live_sums(conn)
    assert live_after[0] <= live_full[0] - 2 and live_after[1] <= live_full[1] - 1  # the old hole
    assert stored(conn) == full  # the totals keep both questions

    new_guest, _new3, new_gcid = setup(conn, demo=True)
    new_registered, _new4, new_rcid = setup(conn)
    assert claim(conn, new_guest, new_gcid, share_caps) == CountedClaim(None, "global")
    assert claim(conn, new_registered, new_rcid, global_caps) == CountedClaim(None, "global")
    assert stored(conn) == full


def test_a_refund_after_the_user_was_deleted_gives_nothing_back(conn: psycopg.Connection) -> None:
    user, _new, cid = setup(conn)
    counted = claim(conn, user, cid, QuestionCaps(user=30, total=BIG))
    assert counted.claim is not None
    after = stored(conn)
    conn.execute("delete from auth.users where id = %s", (user,))
    assert not fail_question(conn, user_id=user, claim=counted.claim)  # the question is gone
    assert not refund_question(conn, user_id=user, usage_date=db_today(conn))  # so is its row
    assert stored(conn) == after  # the day keeps it counted


# ----- refunds and midnight -----


def test_a_refund_lowers_the_claim_days_totals_once_and_never_below_zero(
    conn: psycopg.Connection,
) -> None:
    guest, _new, cid = setup(conn, demo=True)
    before = stored(conn)
    counted = claim(conn, guest, cid, QuestionCaps(user=15, total=BIG, guests=BIG))
    assert counted.claim is not None
    day = db_today(conn)
    assert fail_question(conn, user_id=guest, claim=counted.claim)
    assert refund_question(conn, user_id=guest, usage_date=day)
    assert stored(conn) == before
    # Fenced: a second fail of the same claim changes nothing, so the store never refunds
    # twice; a refund with nothing left to give back changes nothing either.
    assert not fail_question(conn, user_id=guest, claim=counted.claim)
    assert not refund_question(conn, user_id=guest, usage_date=day)
    assert stored(conn) == before
    # Never below zero, even when the stored totals are lower than the counters.
    record_question(conn, user_id=guest, day=day)
    set_stored(conn, 0, 0)
    assert refund_question(conn, user_id=guest, usage_date=day)
    assert stored(conn) == DailyTotals(questions=0, guest_questions=0)


def test_midnight_utc_keeps_each_day_to_itself(conn: psycopg.Connection) -> None:
    """A full yesterday does not block today; a refund of yesterday's question lowers
    yesterday's row, not today's."""
    user, _new, cid = setup(conn)
    today = db_today(conn)
    yesterday = today - dt.timedelta(days=1)
    record_question(conn, user_id=user, day=yesterday)  # asked at 23:59 yesterday
    conn.execute(
        "update ops.daily_question_totals set questions = %s where day = %s", (BIG, yesterday)
    )
    total, _guests = counted_today(conn)
    assert claim(conn, user, cid, QuestionCaps(user=30, total=total + 1)).claim is not None
    today_after = stored(conn, today)
    assert refund_question(conn, user_id=user, usage_date=yesterday)  # refunded after midnight
    assert stored(conn, yesterday).questions == BIG - 1
    assert stored(conn, today) == today_after


# ----- the safety net -----


def test_the_live_sums_hold_the_caps_when_the_stored_totals_are_lower(
    conn: psycopg.Connection,
) -> None:
    """If the triggers were ever missing, the stored totals would fall behind: each cap is
    compared with the greater of the stored total and the live sum."""
    registered, _new, rcid = setup(conn)
    guest, _new2, gcid = setup(conn, demo=True)
    set_stored(conn, 0, 0)
    total, guests = live_sums(conn)
    global_caps = QuestionCaps(user=30, total=total + 1)
    assert claim(conn, registered, rcid, global_caps).claim is not None
    assert claim(conn, registered, rcid, global_caps) == CountedClaim(None, "global")

    set_stored(conn, 0, 0)
    total, guests = live_sums(conn)
    share_caps = QuestionCaps(user=15, total=BIG, guests=guests + 1)
    assert claim(conn, guest, gcid, share_caps).claim is not None
    assert claim(conn, guest, gcid, share_caps) == CountedClaim(None, "global")

    # Control: stored totals above the live sums decide.
    total, guests = live_sums(conn)
    set_stored(conn, total + 5, guests + 5)
    assert claim(conn, registered, rcid, QuestionCaps(user=30, total=total + 1)) == CountedClaim(
        None, "global"
    )
    assert claim(
        conn, guest, gcid, QuestionCaps(user=15, total=BIG, guests=guests + 1)
    ) == CountedClaim(None, "global")


# ----- is_guest() (TD-106) -----


@contextmanager
def browser(
    conn: psycopg.Connection, user: uuid.UUID, claim_value: bool | None
) -> Iterator[psycopg.Connection]:
    """As PostgREST would run a request: role authenticated and the token's claims; with
    claim_value None the token has no is_anonymous claim at all. Always rolled back."""
    claims: dict[str, object] = {"role": "authenticated", "sub": str(user)}
    if claim_value is not None:
        claims["is_anonymous"] = claim_value
    conn.execute("savepoint browser_request")
    try:
        conn.execute(sql.SQL("set local role {}").format(sql.Identifier("authenticated")))
        conn.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(claims),))
        yield conn
    finally:
        conn.execute("rollback to savepoint browser_request")
        conn.execute("release savepoint browser_request")


@pytest.mark.parametrize(("claim_value", "expected"), [(True, True), (False, False), (None, True)])
def test_is_guest_fails_closed_without_the_claim(
    conn: psycopg.Connection, claim_value: bool | None, expected: bool
) -> None:
    user = new_user(conn)  # registered in auth.users: only the token decides
    with browser(conn, user, claim_value) as c:
        assert c.execute("select public.is_guest()").fetchone() == (expected,)
    insert = "insert into public.business_profiles (user_id, business_name) values (%s, 'Shop')"
    with browser(conn, user, claim_value) as c:
        if expected:
            with pytest.raises(pg_errors.InsufficientPrivilege):
                c.execute(insert, (user,))
        else:  # control: a registered token writes its own profile
            assert c.execute(insert, (user,)).rowcount == 1
    # bp_update: a guest token (or one without the claim) changes nothing.
    conn.execute(insert, (user,))  # the owner's role creates the row
    with browser(conn, user, claim_value) as c:
        changed = c.execute(
            "update public.business_profiles set business_name = 'New' where user_id = %s", (user,)
        ).rowcount
    assert changed == (0 if expected else 1)


# ----- several connections (committed marked users, removed at the end) -----


def _askers(w: dict[str, Any], count: int, *, anonymous: bool) -> list[QuestionRequest]:
    """Committed marked users, each with a conversation on the fixture's dataset (inserted
    directly: no committed demo flag)."""
    assert TEST_DATABASE_URL
    requests = []
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as c:
        for _ in range(count):
            user = new_marked_user(c, anonymous=anonymous)
            w["users"].append(user)
            cid = uuid.uuid4()
            c.execute(
                "insert into public.conversations (id, user_id, dataset_id) values (%s, %s, %s)",
                (cid, user, w["new"].dataset_id),
            )
            requests.append(
                QuestionRequest(
                    user_id=user,
                    is_guest=anonymous,
                    conversation_id=cid,
                    client_message_id=uuid.uuid4(),
                    content="q?",
                )
            )
        c.commit()
    return requests


def _together(store: DbQuestionStore, requests: list[QuestionRequest]) -> list[Any]:
    results: list[Any] = [None] * len(requests)
    barrier = threading.Barrier(len(requests))
    slots = SlotPool(16)

    def go(i: int) -> None:
        barrier.wait()
        try:
            results[i] = store.claim(requests[i], slots)
        except AppError as exc:
            results[i] = exc

    threads = [threading.Thread(target=go, args=(i,)) for i in range(len(requests))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results


@pytest.mark.parametrize("anonymous", [False, True], ids=["global", "guests"])
def test_simultaneous_claims_take_the_last_place_once(
    committed: dict[str, Any], anonymous: bool
) -> None:
    requests = _askers(committed, 4, anonymous=anonymous)
    with committed["database"].connection() as c:
        total, guests = counted_today(c)
        before = stored(c)
    limits = (
        {"global_daily_questions": BIG, "global_daily_guest_questions": guests + 1}
        if anonymous
        else {"global_daily_questions": total + 1}
    )
    store = DbQuestionStore(committed["database"], committed["settings"].model_copy(update=limits))
    results = _together(store, requests)
    assert sum(not isinstance(r, AppError) for r in results) == 1, results
    assert sum(isinstance(r, GlobalLimitError) for r in results) == 3, results
    with committed["database"].connection() as c:
        after = stored(c)
    assert after.questions == before.questions + 1
    assert after.guest_questions == before.guest_questions + (1 if anonymous else 0)


def test_the_cleanup_ignores_users_it_did_not_mark(conn: psycopg.Connection) -> None:
    """remove_test_users never touches an unmarked user or their questions (rolled back)."""
    user = new_user(conn)
    record_question(conn, user_id=user, day=db_today(conn))
    before = stored(conn)
    assert remove_test_users(conn, [user]) == (0, 0)
    assert stored(conn) == before
    kept = conn.execute("select count(*) from auth.users where id = %s", (user,)).fetchone()
    assert kept == (1,)


def test_the_cleanup_leaves_the_real_totals_as_they_were() -> None:
    """tests/db_cleanup.py takes the marked users' own questions back out (a guest's too)."""
    assert TEST_DATABASE_URL
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as c:
        before = stored(c)
        c.commit()
        users = [new_marked_user(c), new_marked_user(c, anonymous=True)]
        for user in users:
            record_question(c, user_id=user, day=db_today(c))
        c.commit()
        assert stored(c).questions == before.questions + 2
        c.commit()
        assert remove_test_users(c, users) == (2, 2)
        assert stored(c) == before
        left = c.execute("select count(*) from auth.users where id = any(%s)", (users,)).fetchone()
        assert left == (0,)
