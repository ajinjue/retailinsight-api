"""Migrations 002 and 003 (TD-006, step 7.2): the guest purge, its archives and the ops views.

Runs on the development database (marker db) and skips until 002 is applied there. Every test
runs inside a transaction that is always rolled back, on its own users and the test demo of the
world fixture (flagged inside that transaction, never the real demo). No session-level setting
is ever committed. The purge acts on every guest older than 48 hours, so the tests check their
own users and find their own archive rows by a unique prompt version or model ("marker"); the
archives hold no ids.

The injected failure is a trigger on ops.run_archive, created and dropped in a savepoint, so no
table the site uses is altered.

The waiting itself (a concurrent API write blocked by the purge's row locks) needs two
connections and committed rows, which the dev rules forbid; it relies on PostgreSQL's row and
foreign key locks. These tests check instead, on one connection, that the function takes its
locks in the fixed order before it archives or deletes anything (test_the_purge_locks_first...).

The owner runs these right after applying 002 and 003 (docs/lovable/step-7-2-guest-cleanup.md).
"""

from __future__ import annotations

import datetime as dt
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql

from tests.test_db_demo_guard import savepoint, state
from tests.test_db_security import World, as_role, seed_account
from tests.test_db_security import conn as conn  # noqa: F401 - fixture
from tests.test_db_security import world as world  # noqa: F401 - fixture

pytestmark = pytest.mark.db

SKIP_002 = (
    "migration 002 (ops.purge_guest_users) is not applied to this database; apply 002 and 003 "
    "through Lovable (docs/lovable/step-7-2-guest-cleanup.md)"
)
TOOL = "aggregate_metric"
# A day no real run has: the view tests read only their own rows.
TEST_DAY = dt.date(2001, 2, 3)
OPS_VIEWS = (
    "daily_usage",
    "tool_usage",
    "llm_cost",
    "quality",
    "feedback_summary",
    "purge_health",
)
ARCHIVES = ("feedback_archive", "run_archive")
USER_TABLES = (
    "conversations",
    "messages",
    "analysis_runs",
    "saved_insights",
    "answer_feedback",
    "usage_counters",
)


@pytest.fixture(autouse=True)
def purge_applied(conn: psycopg.Connection) -> None:  # noqa: F811 - the imported fixture
    row = conn.execute("select to_regprocedure('ops.purge_guest_users()') is not null").fetchone()
    if row is None or not row[0]:
        pytest.skip(SKIP_002)


@dataclass(frozen=True)
class Guest:
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    marker: str


def marker() -> str:
    return f"test-{uuid.uuid4().hex}"


def add_guest(
    conn: psycopg.Connection,
    world: World,
    *,
    hours: int = 72,
    anonymous: bool = True,
    tool: str = TOOL,
    model: str | None = None,
    when: dt.datetime | None = None,
) -> Guest:
    """A user created `hours` ago with a demo conversation, a question and an answer, a run with
    full telemetry, a saved insight, a thumbs-down with a comment and a usage counter row. The
    run's prompt version is a unique marker; the run and the rating are dated `when`."""
    user_id, cid, run_id, insight_id = (uuid.uuid4() for _ in range(4))
    tag = marker()
    at = when or dt.datetime.now(dt.UTC)
    conn.execute(
        "insert into auth.users (id, is_anonymous, created_at)"
        " values (%s, %s, now() - make_interval(hours => %s))",
        (user_id, anonymous, hours),
    )
    conn.execute(
        "insert into public.conversations (id, user_id, dataset_id) values (%s, %s, %s)",
        (cid, user_id, world.demo.dataset_id),
    )
    conn.execute(
        "insert into public.analysis_runs (id, conversation_id, user_id, dataset_version_id,"
        " tool_name, status, model, effort, prompt_version, input_tokens, output_tokens,"
        " est_cost_usd, llm_ms, tool_ms, validation_retries, grounding_passed,"
        " explanation_source, parameters_json, result_json, created_at)"
        " values (%s, %s, %s, %s, %s, 'success', %s, 'low', %s, 1200, 300, 0.004500, 900, 12,"
        " 1, true, 'ai', '{\"metric\": \"sales\"}', '{\"value\": 1}', %s)",
        (run_id, cid, user_id, world.demo.version_id, tool, model or "test-model", tag, at),
    )
    conn.execute(
        "insert into public.messages (conversation_id, user_id, role, content, client_message_id)"
        " values (%s, %s, 'user', 'A private question', %s)",
        (cid, user_id, uuid.uuid4()),
    )
    conn.execute(
        "insert into public.messages (conversation_id, user_id, role, content, analysis_run_id)"
        " values (%s, %s, 'assistant', 'An answer.', %s)",
        (cid, user_id, run_id),
    )
    conn.execute(
        "insert into public.saved_insights (id, user_id, analysis_run_id, title, answer_json,"
        " dataset_id) values (%s, %s, %s, 'Sales', '{\"kind\": \"answer\"}', %s)",
        (insight_id, user_id, run_id, world.demo.dataset_id),
    )
    conn.execute(
        "insert into public.answer_feedback (analysis_run_id, user_id, rating, comment,"
        " created_at) values (%s, %s, -1, 'A private comment', %s)",
        (run_id, user_id, at),
    )
    conn.execute(
        "insert into public.usage_counters (user_id, usage_date, questions)"
        " values (%s, date '2026-01-01', 1)",
        (user_id,),
    )
    return Guest(user_id, cid, run_id, tag)


def purge(conn: psycopg.Connection) -> int:
    row = conn.execute("select ops.purge_guest_users()").fetchone()
    assert row is not None
    return int(row[0])


def user_rows(conn: psycopg.Connection, user_id: uuid.UUID) -> dict[str, int]:
    counts = {}
    for table in ("users", *USER_TABLES):
        schema = "auth" if table == "users" else "public"
        column = "id" if table == "users" else "user_id"
        query = sql.SQL("select count(*) from {}.{} where {} = %s").format(
            sql.Identifier(schema), sql.Identifier(table), sql.Identifier(column)
        )
        row = conn.execute(query, (user_id,)).fetchone()
        assert row is not None
        counts[table] = int(row[0])
    return counts


ALL_KEPT = {"users": 1, **{t: 1 for t in USER_TABLES}, "messages": 2}
ALL_GONE = {"users": 0, **{t: 0 for t in USER_TABLES}}


def archived_ratings(conn: psycopg.Connection, tag: str) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "select rated_on, rating, tool_name, model, prompt_version from ops.feedback_archive"
            " where prompt_version = %s",
            (tag,),
        ).fetchall()
    ]


def archived_runs(conn: psycopg.Connection, tag: str) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "select run_on, tool_name, status, model, effort, prompt_version, input_tokens,"
            " output_tokens, est_cost_usd, llm_ms, tool_ms, validation_retries, grounding_passed,"
            " explanation_source from ops.run_archive where prompt_version = %s",
            (tag,),
        ).fetchall()
    ]


def health(conn: psycopg.Connection) -> tuple[int, int]:
    row = conn.execute(
        "select overdue_guests, skipped_demo_owners from ops.purge_health"
    ).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def utc_today(conn: psycopg.Connection) -> dt.date:
    row = conn.execute("select (now() at time zone 'UTC')::date").fetchone()
    assert row is not None
    value = row[0]
    assert isinstance(value, dt.date)
    return value


# ----- the archives -----


def test_the_archives_hold_no_text_and_no_ids(conn: psycopg.Connection) -> None:
    columns = {
        table: [
            r[0]
            for r in conn.execute(
                "select column_name from information_schema.columns"
                " where table_schema = 'ops' and table_name = %s order by ordinal_position",
                (table,),
            ).fetchall()
        ]
        for table in ARCHIVES
    }
    assert columns == {
        "feedback_archive": [
            "archived_on",
            "rated_on",
            "rating",
            "tool_name",
            "model",
            "prompt_version",
        ],
        "run_archive": [
            "archived_on",
            "run_on",
            "tool_name",
            "status",
            "model",
            "effort",
            "prompt_version",
            "input_tokens",
            "output_tokens",
            "est_cost_usd",
            "llm_ms",
            "tool_ms",
            "validation_retries",
            "grounding_passed",
            "explanation_source",
        ],
    }
    dates = conn.execute(
        "select count(*) from information_schema.columns where table_schema = 'ops'"
        " and table_name = any(%s) and column_name like '%%\\_on' and data_type = 'date'",
        (list(ARCHIVES),),
    ).fetchone()
    assert dates == (4,)  # days only, no time of day
    rls = conn.execute(
        "select bool_and(c.relrowsecurity) from pg_class c"
        " where c.oid in ('ops.feedback_archive'::regclass, 'ops.run_archive'::regclass)"
    ).fetchone()
    assert rls == (True,)


def test_the_purge_archives_a_rating_as_day_and_numbers_only(
    conn: psycopg.Connection, world: World
) -> None:
    # 23:30 UTC: the archived day is the UTC date, whatever the session time zone.
    when = dt.datetime(2026, 12, 20, 23, 30, tzinfo=dt.UTC)
    guest = add_guest(conn, world, when=when)
    purge(conn)
    assert archived_ratings(conn, guest.marker) == [
        (dt.date(2026, 12, 20), -1, TOOL, "test-model", guest.marker)
    ]
    on = conn.execute(
        "select archived_on from ops.feedback_archive where prompt_version = %s", (guest.marker,)
    ).fetchone()
    assert on == (utc_today(conn),)


def test_the_purge_archives_run_telemetry_without_ids(
    conn: psycopg.Connection, world: World
) -> None:
    when = dt.datetime(2026, 12, 21, 8, 0, tzinfo=dt.UTC)
    guest = add_guest(conn, world, when=when)
    purge(conn)
    assert archived_runs(conn, guest.marker) == [
        (
            dt.date(2026, 12, 21),
            TOOL,
            "success",
            "test-model",
            "low",
            guest.marker,
            1200,
            300,
            Decimal("0.004500"),
            900,
            12,
            1,
            True,
            "ai",
        )
    ]


# ----- who is deleted and who is kept -----


def test_an_old_guest_loses_everything_and_the_demo_stays(
    conn: psycopg.Connection, world: World
) -> None:
    before = state(conn, world.demo.user_id)
    guest = add_guest(conn, world)
    assert user_rows(conn, guest.user_id) == ALL_KEPT
    assert purge(conn) >= 1
    assert user_rows(conn, guest.user_id) == ALL_GONE
    assert state(conn, world.demo.user_id) == before


def test_a_cleared_run_and_a_detached_insight_are_purged(
    conn: psycopg.Connection, world: World
) -> None:
    guest = add_guest(conn, world)
    # The guest deletes the conversation (007): the run stays as a cleared cost record, the
    # rating goes, the insight loses its run link.
    conn.execute("delete from public.conversations where id = %s", (guest.conversation_id,))
    cleared = conn.execute(
        "select conversation_id, parameters_json, result_json from public.analysis_runs"
        " where id = %s",
        (guest.run_id,),
    ).fetchone()
    assert cleared == (None, {}, None)
    detached = conn.execute(
        "select analysis_run_id from public.saved_insights where user_id = %s", (guest.user_id,)
    ).fetchone()
    assert detached == (None,)

    purge(conn)

    assert user_rows(conn, guest.user_id) == ALL_GONE
    assert archived_ratings(conn, guest.marker) == []  # deleted with the conversation
    assert len(archived_runs(conn, guest.marker)) == 1  # the cost record is kept


def test_a_guest_younger_than_48_hours_is_kept(conn: psycopg.Connection, world: World) -> None:
    guest = add_guest(conn, world, hours=47)
    purge(conn)
    assert user_rows(conn, guest.user_id) == ALL_KEPT
    assert archived_ratings(conn, guest.marker) == []
    assert archived_runs(conn, guest.marker) == []


def test_old_registered_users_and_the_demo_account_are_kept(
    conn: psycopg.Connection, world: World
) -> None:
    registered = add_guest(conn, world, anonymous=False)
    conn.execute(
        "update auth.users set created_at = now() - interval '30 days' where id = any(%s)",
        ([world.owner.user_id, world.demo.user_id],),
    )
    before = state(conn, world.owner.user_id, world.demo.user_id)
    purge(conn)
    assert user_rows(conn, registered.user_id) == ALL_KEPT
    assert user_rows(conn, world.owner.user_id)["users"] == 1
    assert user_rows(conn, world.owner.user_id)["analysis_runs"] == 1
    assert user_rows(conn, world.demo.user_id)["users"] == 1
    assert state(conn, world.owner.user_id, world.demo.user_id) == before
    assert archived_ratings(conn, registered.marker) == []


def test_a_guest_who_registered_is_kept(conn: psycopg.Connection, world: World) -> None:
    converted = add_guest(conn, world, hours=72)
    # Linking an email to an anonymous account keeps the id and clears is_anonymous.
    conn.execute("update auth.users set is_anonymous = false where id = %s", (converted.user_id,))
    purge(conn)
    assert user_rows(conn, converted.user_id) == ALL_KEPT
    assert archived_ratings(conn, converted.marker) == []
    assert archived_runs(conn, converted.marker) == []


def test_a_demo_owner_marked_anonymous_is_skipped_and_reported(
    conn: psycopg.Connection, world: World
) -> None:
    _, skipped_before = health(conn)
    wrong = seed_account(conn, anonymous=True, demo=True, history=False)
    conn.execute(
        "update auth.users set created_at = now() - interval '3 days' where id = %s",
        (wrong.user_id,),
    )
    assert health(conn)[1] == skipped_before + 1
    guest = add_guest(conn, world)
    before = state(conn, wrong.user_id)

    purge(conn)  # 005 would refuse the demo owner's delete and abort everything

    assert user_rows(conn, guest.user_id) == ALL_GONE
    assert user_rows(conn, wrong.user_id)["users"] == 1
    assert state(conn, wrong.user_id) == before


# ----- one failure leaves nothing half done -----


def test_a_failure_rolls_back_the_archived_ratings_and_deletes_nobody(
    conn: psycopg.Connection, world: World
) -> None:
    guest = add_guest(conn, world)
    with savepoint(conn, "injected_failure"):
        conn.execute(
            "create function ops.test_fail_run_archive() returns trigger language plpgsql as"
            " $$ begin raise exception 'injected failure' using errcode = 'P0001'; end $$"
        )
        conn.execute(
            "create trigger test_fail_run_archive before insert on ops.run_archive"
            " for each row execute function ops.test_fail_run_archive()"
        )
        with savepoint(conn, "failed_purge"), pytest.raises(psycopg.Error) as caught:
            purge(conn)
        assert caught.value.sqlstate == "P0001"
        assert caught.value.diag.message_primary == "injected failure"
        # The ratings were archived before the run archive failed; they rolled back with it.
        assert archived_ratings(conn, guest.marker) == []
        assert archived_runs(conn, guest.marker) == []
        assert user_rows(conn, guest.user_id) == ALL_KEPT
    # Control: without the trigger the same purge archives the rating and deletes the guest.
    purge(conn)
    assert len(archived_ratings(conn, guest.marker)) == 1
    assert user_rows(conn, guest.user_id) == ALL_GONE


# ----- the browser roles -----


def test_browser_roles_cannot_run_the_purge(conn: psycopg.Connection, world: World) -> None:
    for role, user in (("anon", None), ("authenticated", world.guest)):
        with as_role(conn, role, user, anonymous=True), pytest.raises(psycopg.Error) as caught:
            conn.execute("select ops.purge_guest_users()")
        assert caught.value.sqlstate == "42501", (role, caught.value.sqlstate)
        allowed = conn.execute(
            "select has_function_privilege(%s, 'ops.purge_guest_users()', 'execute')", (role,)
        ).fetchone()
        assert allowed == (False,), role
    allowed = conn.execute(
        "select has_function_privilege('service_role', 'ops.purge_guest_users()', 'execute')"
    ).fetchone()
    assert allowed == (False,)
    # Control: the database role the job uses can run it.
    assert purge(conn) >= 0


def test_browser_roles_cannot_read_the_ops_views_or_archives(
    conn: psycopg.Connection, world: World
) -> None:
    for name in (*OPS_VIEWS, *ARCHIVES):
        query = sql.SQL("select count(*) from ops.{}").format(sql.Identifier(name))
        # Control: the owner's role reads it.
        assert conn.execute(query).fetchone() is not None
        for role, user in (("anon", None), ("authenticated", world.owner)):
            with as_role(conn, role, user), pytest.raises(psycopg.Error) as caught:
                conn.execute(query)
            assert caught.value.sqlstate == "42501", (name, role, caught.value.sqlstate)
    for role in ("anon", "authenticated", "service_role"):
        usage = conn.execute("select has_schema_privilege(%s, 'ops', 'usage')", (role,)).fetchone()
        assert usage == (False,), role


def test_no_role_but_the_owner_has_privileges_on_ops_objects(conn: psycopg.Connection) -> None:
    # The second barrier behind the closed ops schema: the per-object revokes in 002 and 003.
    every = "select, insert, update, delete, truncate, references, trigger"
    for name in (*OPS_VIEWS, *ARCHIVES):
        for role in ("anon", "authenticated", "service_role"):
            held = conn.execute(
                "select has_table_privilege(%s, %s, %s)", (role, f"ops.{name}", every)
            ).fetchone()
            assert held == (False,), (name, role)
    # Control: the owner's role has them.
    owner = conn.execute(
        "select has_table_privilege(current_user, 'ops.run_archive', 'select')"
    ).fetchone()
    assert owner == (True,)


# ----- the function itself -----


def purge_source(conn: psycopg.Connection) -> str:
    row = conn.execute(
        "select prosrc from pg_proc where oid = 'ops.purge_guest_users()'::regprocedure"
    ).fetchone()
    assert row is not None
    without_comments = re.sub(r"--[^\n]*", "", str(row[0]))
    return " ".join(without_comments.lower().split())


def test_the_purge_function_is_hardened(conn: psycopg.Connection) -> None:
    row = conn.execute(
        "select prosecdef, proconfig, prorettype::regtype::text from pg_proc"
        " where oid = 'ops.purge_guest_users()'::regprocedure"
    ).fetchone()
    assert row is not None
    definer, config, returns = row
    assert definer is False
    assert sorted(config) == ["lock_timeout=5s", 'search_path=""']
    assert returns == "integer"


def test_the_purge_locks_first_in_a_fixed_order_and_deletes_only_what_it_locked(
    conn: psycopg.Connection,
) -> None:
    source = purge_source(conn)
    steps = [
        "where pg_catalog.row_security_active(t)",
        "raise exception",
        "from auth.users u where u.is_anonymous",
        "order by u.id for update of u",
        "perform 1 from public.conversations c where c.user_id = any (guest_ids)"
        " order by c.id for update",
        "perform 1 from public.answer_feedback f where f.user_id = any (guest_ids)"
        " order by f.id for update",
        "perform 1 from public.analysis_runs r where r.user_id = any (guest_ids)"
        " order by r.id for update",
        "insert into ops.feedback_archive",
        "insert into ops.run_archive",
        "delete from auth.users u where u.id = any (guest_ids)",
    ]
    positions = []
    for step in steps:
        assert source.count(step) == 1, step
        positions.append(source.index(step))
    assert positions == sorted(positions)
    assert source.count("delete from") == 1
    assert source.count("guest_ids :=") == 0  # collected once, by the locking select
    # Every matching row is locked and waited for: no skipped, refused or capped locks.
    for weakened in ("skip locked", "nowait", "limit"):
        assert weakened not in source, weakened


def test_the_purge_stops_before_anything_when_row_security_applies(
    conn: psycopg.Connection, world: World
) -> None:
    guest = add_guest(conn, world)
    # authenticated has row-level security on the public tables and no UPDATE on auth.users:
    # if the check did not come first, locking the guests would fail with 42501 instead.
    with savepoint(conn, "rls_role"):
        conn.execute("grant usage on schema ops to authenticated")
        conn.execute("grant execute on function ops.purge_guest_users() to authenticated")
        with as_role(conn, "authenticated", world.owner), pytest.raises(psycopg.Error) as caught:
            conn.execute("select ops.purge_guest_users()")
    assert caught.value.sqlstate == "P0001", caught.value.sqlstate
    message = str(caught.value.diag.message_primary)
    assert message.startswith(
        "ops.purge_guest_users: row-level security applies to role authenticated on "
    ), message
    assert "public.answer_feedback" in message
    assert "public.analysis_runs" in message
    assert message.endswith("nothing was purged")
    assert user_rows(conn, guest.user_id) == ALL_KEPT
    assert archived_ratings(conn, guest.marker) == []
    # Control: the owner's role is not under row-level security and purges the guest.
    purge(conn)
    assert user_rows(conn, guest.user_id) == ALL_GONE


# ----- the views -----


def test_cost_tool_and_quality_views_keep_purged_runs(
    conn: psycopg.Connection, world: World
) -> None:
    tag = marker()
    when = dt.datetime.combine(TEST_DAY, dt.time(12), tzinfo=dt.UTC)
    add_guest(conn, world, tool=tag, model=tag, when=when)
    add_guest(conn, world, tool=tag, model=tag, when=when, anonymous=False)
    queries = (
        ("select * from ops.tool_usage where day = %s and tool_name = %s", (TEST_DAY, tag)),
        ("select * from ops.llm_cost where day = %s and model = %s", (TEST_DAY, tag)),
        ("select * from ops.quality where day = %s", (TEST_DAY,)),
    )

    def read() -> list[list[tuple[object, ...]]]:
        return [[tuple(r) for r in conn.execute(q, p).fetchall()] for q, p in queries]

    before = read()
    assert [len(rows) for rows in before] == [1, 1, 1]
    assert before[0][0][2] == 2  # tool_usage.calls: the guest's run and the registered one
    purge(conn)
    assert read() == before


def test_feedback_summary_counts_a_guest_rating_once_across_the_purge(
    conn: psycopg.Connection, world: World
) -> None:
    tag = marker()
    when = dt.datetime.combine(TEST_DAY, dt.time(12), tzinfo=dt.UTC)
    add_guest(conn, world, model=tag, when=when)
    query = "select ratings, positive_rate from ops.feedback_summary where day = %s and model = %s"
    before = conn.execute(query, (TEST_DAY, tag)).fetchall()
    assert [tuple(r) for r in before] == [(1, Decimal("0.000"))]
    purge(conn)
    after = conn.execute(query, (TEST_DAY, tag)).fetchall()
    assert [tuple(r) for r in after] == [(1, Decimal("0.000"))]


# ----- the job and its health -----


def test_the_purge_job_runs_every_hour(conn: psycopg.Connection) -> None:
    job = conn.execute(
        "select schedule, command, active from cron.job where jobname = 'purge-guest-users'"
    ).fetchall()
    assert [tuple(r) for r in job] == [("15 * * * *", "select ops.purge_guest_users()", True)]
    # The job runs as the role that scheduled it; that role must not be under row-level
    # security (the function also refuses to run if it is).
    bypass = conn.execute(
        "select r.rolbypassrls from cron.job j join pg_roles r on r.rolname = j.username"
        " where j.jobname = 'purge-guest-users'"
    ).fetchone()
    assert bypass == (True,)


def test_purge_health_reports_an_overdue_guest(conn: psycopg.Connection, world: World) -> None:
    overdue_before, _ = health(conn)
    add_guest(conn, world, hours=51)
    add_guest(conn, world, hours=49)  # due, not yet overdue
    assert health(conn)[0] == overdue_before + 1
    row = conn.execute("select job_active, schedule from ops.purge_health").fetchone()
    assert row == (True, "15 * * * *")


def test_the_purge_probe_query_reads_the_view_and_sees_an_overdue_guest(
    conn: psycopg.Connection, world: World
) -> None:
    """TD-102 (step 7.4): /health/purge's query runs as the API's role; an overdue guest turns
    it unhealthy."""
    from app.db.probe import _PURGE_HEALTH_SQL, purge_ok

    row = conn.execute(_PURGE_HEALTH_SQL).fetchone()
    assert row is not None and isinstance(row[0], bool)
    add_guest(conn, world, hours=51)
    assert purge_ok(conn.execute(_PURGE_HEALTH_SQL).fetchone()) is False
