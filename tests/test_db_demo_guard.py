"""Migration 011 (TD-100): the demo's rows are read-only in the database (step 7.1).

Runs on the development database (marker db) and skips until 011 is applied there. Every test
runs inside a transaction that is always rolled back, works only on its own users and its own
test demo (flagged inside that transaction, never committed), and never targets the real demo.
The db tests may connect through the transaction pooler, so no session-level setting is ever
committed and a lock-taking statement runs in a savepoint that is rolled back at once.

Each refusal is exact (SQLSTATE P0001 with the guard's own detail, and the demo's rows
unchanged) and has a control: the same statement with the maintenance hatch open changes one
row, or, where 005's delete guard refuses even then, the same statement on a non-demo row does.

The owner runs these: `uv run --env-file .env pytest -q -m db tests/test_db_demo_guard.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest
from psycopg import sql

from app.db.repositories import demo as demo_repo
from app.db.repositories.conversations import delete_conversation, rename_conversation
from app.db.repositories.datasets import (
    create_prepared_version,
    delete_dataset,
    get_owned_dataset,
    update_columns,
)
from app.db.repositories.demo import demo_maintenance
from app.db.repositories.feedback import save_rating
from app.db.repositories.insights import save_insight
from app.schemas.datasets import ColumnUpdate
from tests.test_db_datasets import register
from tests.test_db_demo import demo_history
from tests.test_db_feedback import answered
from tests.test_db_prepare import new_version
from tests.test_db_security import Account, World, as_role, new_user, seed_account
from tests.test_db_security import conn as conn  # noqa: F401 - fixture
from tests.test_db_security import world as world  # noqa: F401 - fixture
from tests.test_db_seed_demo import final_step, version_1
from tests.test_db_seed_demo import new_user as new_seed_user

pytestmark = pytest.mark.db

SKIP_011 = (
    "migration 011 (TD-100 demo guard) is not applied to this database; apply it through "
    "Lovable (docs/lovable/td-100-demo-guard.md)"
)
DETAIL = "demo is read-only"
HATCH = "retailinsight.demo_maintenance"
PROFILE_UPDATE = "update public.business_profiles set business_name = %s where id = %s"
GUARDED = ("datasets", "dataset_versions", "dataset_columns", "business_profiles")


@pytest.fixture(autouse=True)
def guard_applied(conn: psycopg.Connection) -> None:  # noqa: F811 - the imported fixture
    row = conn.execute("select to_regprocedure('public.guard_demo_rows()') is not null").fetchone()
    if row is None or not row[0]:
        pytest.skip(SKIP_011)


@contextmanager
def savepoint(conn: psycopg.Connection, name: str = "guard_step") -> Iterator[None]:
    conn.execute(f"savepoint {name}")
    try:
        yield
    finally:
        conn.execute(f"rollback to savepoint {name}")
        conn.execute(f"release savepoint {name}")


def refused(
    conn: psycopg.Connection, statement: str, params: tuple[Any, ...] = ()
) -> psycopg.Error:
    """The statement fails with P0001; its effects (none) end with the savepoint."""
    with savepoint(conn, "refused"), pytest.raises(psycopg.Error) as caught:
        conn.execute(statement, params)
    assert caught.value.sqlstate == "P0001", caught.value.sqlstate
    return caught.value


def refused_by_011(conn: psycopg.Connection, statement: str, params: tuple[Any, ...] = ()) -> None:
    error = refused(conn, statement, params)
    assert error.diag.message_detail == DETAIL, error.diag.message_primary


def hatch_value(conn: psycopg.Connection) -> str | None:
    row = conn.execute("select current_setting(%s, true)", (HATCH,)).fetchone()
    return None if row is None else row[0]


STATE_SQL = (
    "select json_build_object("
    " 'ds', (select json_agg(row_to_json(d) order by d.id) from public.datasets d"
    "        where d.user_id = any(%(u)s)),"
    " 'dv', (select json_agg(row_to_json(v) order by v.id) from public.dataset_versions v"
    "        join public.datasets d on d.id = v.dataset_id where d.user_id = any(%(u)s)),"
    " 'dc', (select json_agg(row_to_json(c) order by c.id) from public.dataset_columns c"
    "        join public.dataset_versions v on v.id = c.dataset_version_id"
    "        join public.datasets d on d.id = v.dataset_id where d.user_id = any(%(u)s)),"
    " 'bp', (select json_agg(row_to_json(b) order by b.id) from public.business_profiles b"
    "        where b.user_id = any(%(u)s)))::text"
)


def state(conn: psycopg.Connection, *users: uuid.UUID) -> str:
    """Every dataset, version, column and profile row of these users, as text."""
    row = conn.execute(STATE_SQL, {"u": list(users)}).fetchone()
    assert row is not None
    return str(row[0])


# ----- the triggers and the function -----


def guard_triggers(conn: psycopg.Connection) -> dict[str, tuple[str, int, str]]:
    rows = conn.execute(
        "select t.tgname, c.relname, t.tgtype, t.tgenabled from pg_trigger t"
        " join pg_class c on c.oid = t.tgrelid"
        " where t.tgfoid = 'public.guard_demo_rows()'::regprocedure and not t.tgisinternal"
    ).fetchall()
    return {r[0]: (r[1], int(r[2]), str(r[3])) for r in rows}


def test_every_guard_trigger_is_in_place_and_enabled(conn: psycopg.Connection) -> None:
    # tgtype bits: 1 row, 2 before, 4 insert, 8 delete, 16 update, 32 truncate.
    prefixes = {
        "datasets": "ds",
        "dataset_versions": "dv",
        "dataset_columns": "dc",
        "business_profiles": "bp",
    }
    expected = {}
    for table, p in prefixes.items():
        expected[f"trg_{p}_read_only_demo"] = (table, 1 | 2 | 4 | 8 | 16, "O")
        expected[f"trg_{p}_read_only_demo_truncate"] = (table, 2 | 32, "O")
    assert guard_triggers(conn) == expected


def test_the_guard_function_stays_hardened(conn: psycopg.Connection) -> None:
    row = conn.execute(
        "select p.prosecdef, p.proconfig,"
        " has_function_privilege('anon', p.oid, 'execute'),"
        " has_function_privilege('authenticated', p.oid, 'execute')"
        " from pg_catalog.pg_proc p where p.oid = 'public.guard_demo_rows()'::regprocedure"
    ).fetchone()
    assert row is not None
    security_definer, config, anon_can_execute, authenticated_can_execute = row
    assert security_definer is False
    assert config is not None and any(c.startswith("search_path=") for c in config)
    assert (anon_can_execute, authenticated_can_execute) == (False, False)


# ----- every change to the demo's rows, with a control -----


@dataclass(frozen=True)
class Case:
    statement: str
    params: tuple[Any, ...]
    extra_users: tuple[uuid.UUID, ...] = ()
    # Refused by 005's delete guard, which fires first and which the hatch does not open; the
    # control is then this statement on a non-demo row, run without the hatch.
    by_005: tuple[str, tuple[Any, ...]] | None = None


def _ids(a: Account) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    assert a.dataset_id and a.version_id and a.column_id and a.profile_id
    return a.user_id, a.dataset_id, a.version_id, a.column_id, a.profile_id


def _extra_version(conn: psycopg.Connection, dataset_id: uuid.UUID, *, status: str) -> uuid.UUID:
    """A second, non-current version (the hatch must be open when the dataset is the demo)."""
    version_id = uuid.uuid4()
    conn.execute(
        "insert into public.dataset_versions (id, dataset_id, version_no, kind, status)"
        " values (%s, %s, 2, 'prepared', %s)",
        (version_id, dataset_id, status),
    )
    return version_id


def _case_ds_insert_flagged(conn: psycopg.Connection, w: World) -> Case:
    user, _, _, _, profile = _ids(w.demo)
    return Case(
        "insert into public.datasets (user_id, business_profile_id, name, original_filename,"
        " file_type, is_demo) values (%s, %s, 'x', 'x.csv', 'csv', true)",
        (user, profile),
    )


def _case_ds_rename(conn: psycopg.Connection, w: World) -> Case:
    return Case("update public.datasets set name = 'renamed' where id = %s", (w.demo.dataset_id,))


def _case_ds_flag(conn: psycopg.Connection, w: World) -> Case:
    return Case("update public.datasets set is_demo = true where id = %s", (w.owner.dataset_id,))


def _case_ds_unflag(conn: psycopg.Connection, w: World) -> Case:
    return Case("update public.datasets set is_demo = false where id = %s", (w.demo.dataset_id,))


def _case_ds_switch_version(conn: psycopg.Connection, w: World) -> Case:
    with demo_maintenance(conn):
        other = _extra_version(conn, w.demo.dataset_id, status="ready")
    return Case(
        "update public.datasets set current_version_id = %s where id = %s",
        (other, w.demo.dataset_id),
    )


def _case_ds_clear_profile_link(conn: psycopg.Connection, w: World) -> Case:
    return Case(
        "update public.datasets set business_profile_id = null where id = %s",
        (w.demo.dataset_id,),
    )


def _case_ds_delete(conn: psycopg.Connection, w: World) -> Case:
    delete = "delete from public.datasets where id = %s"
    return Case(delete, (w.demo.dataset_id,), by_005=(delete, (w.owner.dataset_id,)))


def _case_dv_insert(conn: psycopg.Connection, w: World) -> Case:
    return Case(
        "insert into public.dataset_versions (dataset_id, version_no, kind, status)"
        " values (%s, 99, 'prepared', 'ready')",
        (w.demo.dataset_id,),
    )


def _case_dv_update(conn: psycopg.Connection, w: World) -> Case:
    return Case(
        "update public.dataset_versions set error_message = 'x' where id = %s",
        (w.demo.version_id,),
    )


def _case_dv_delete_unready(conn: psycopg.Connection, w: World) -> Case:
    with demo_maintenance(conn):  # 005 allows deleting it; 011 needs the hatch
        failed = _extra_version(conn, w.demo.dataset_id, status="failed")
    return Case("delete from public.dataset_versions where id = %s", (failed,))


def _case_dv_delete_ready(conn: psycopg.Connection, w: World) -> Case:
    delete = "delete from public.dataset_versions where id = %s"
    return Case(delete, (w.demo.version_id,), by_005=(delete, (w.owner.version_id,)))


def _case_dv_move_out(conn: psycopg.Connection, w: World) -> Case:
    with demo_maintenance(conn):
        extra = _extra_version(conn, w.demo.dataset_id, status="ready")
    return Case(
        "update public.dataset_versions set dataset_id = %s where id = %s",
        (w.owner.dataset_id, extra),
    )


def _case_dv_move_in(conn: psycopg.Connection, w: World) -> Case:
    assert w.owner.dataset_id
    extra = _extra_version(conn, w.owner.dataset_id, status="ready")
    return Case(
        "update public.dataset_versions set dataset_id = %s where id = %s",
        (w.demo.dataset_id, extra),
    )


def _case_dc_insert(conn: psycopg.Connection, w: World) -> Case:
    return Case(
        "insert into public.dataset_columns (dataset_version_id, position, column_name,"
        " inferred_type) values (%s, 99, 'added', 'string')",
        (w.demo.version_id,),
    )


def _case_dc_update(conn: psycopg.Connection, w: World) -> Case:
    return Case(
        "update public.dataset_columns set description = 'x' where id = %s", (w.demo.column_id,)
    )


def _case_dc_delete(conn: psycopg.Connection, w: World) -> Case:
    return Case("delete from public.dataset_columns where id = %s", (w.demo.column_id,))


def _case_dc_move_out(conn: psycopg.Connection, w: World) -> Case:
    return Case(
        "update public.dataset_columns set dataset_version_id = %s, column_name = 'moved'"
        " where id = %s",
        (w.owner.version_id, w.demo.column_id),
    )


def _case_dc_move_in(conn: psycopg.Connection, w: World) -> Case:
    return Case(
        "update public.dataset_columns set dataset_version_id = %s, column_name = 'moved'"
        " where id = %s",
        (w.demo.version_id, w.owner.column_id),
    )


def _case_bp_update_linked(conn: psycopg.Connection, w: World) -> Case:
    return Case(PROFILE_UPDATE, ("Changed", w.demo.profile_id))


def _case_bp_update_unlinked(conn: psycopg.Connection, w: World) -> Case:
    # The API reads the demo profile by owner, so clearing the link must not open it.
    with demo_maintenance(conn):
        conn.execute(
            "update public.datasets set business_profile_id = null where id = %s",
            (w.demo.dataset_id,),
        )
    return Case(PROFILE_UPDATE, ("Changed", w.demo.profile_id))


def _case_bp_delete(conn: psycopg.Connection, w: World) -> Case:
    return Case("delete from public.business_profiles where id = %s", (w.demo.profile_id,))


def _case_bp_insert_after_delete(conn: psycopg.Connection, w: World) -> Case:
    with demo_maintenance(conn):
        conn.execute("delete from public.business_profiles where id = %s", (w.demo.profile_id,))
    return Case(
        "insert into public.business_profiles (user_id, business_name) values (%s, 'Replaced')",
        (w.demo.user_id,),
    )


def _case_bp_move_in(conn: psycopg.Connection, w: World) -> Case:
    with demo_maintenance(conn):
        conn.execute("delete from public.business_profiles where id = %s", (w.demo.profile_id,))
    other = new_user(conn)
    profile = conn.execute(
        "insert into public.business_profiles (user_id, business_name) values (%s, 'Other')"
        " returning id",
        (other,),
    ).fetchone()
    assert profile is not None
    return Case(
        "update public.business_profiles set user_id = %s where id = %s",
        (w.demo.user_id, profile[0]),
        extra_users=(other,),
    )


CASES: dict[str, Callable[[psycopg.Connection, World], Case]] = {
    name.removeprefix("_case_"): fn
    for name, fn in sorted(globals().items())
    if name.startswith("_case_") and callable(fn)
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_change_to_the_demo_is_refused_and_works_only_in_maintenance(
    conn: psycopg.Connection, world: World, name: str
) -> None:
    case = CASES[name](conn, world)
    users = (world.demo.user_id, world.owner.user_id, *case.extra_users)
    assert hatch_value(conn) in (None, "")  # the setups closed the hatch again
    before = state(conn, *users)
    if case.by_005 is None:
        refused_by_011(conn, case.statement, case.params)
    else:
        error = refused(conn, case.statement, case.params)
        assert "demo" in str(error.diag.message_primary)
    assert state(conn, *users) == before
    with savepoint(conn):  # the control
        if case.by_005 is None:
            with demo_maintenance(conn):
                assert conn.execute(case.statement, case.params).rowcount == 1
        else:
            statement, params = case.by_005
            assert conn.execute(statement, params).rowcount == 1


def test_005_still_refuses_demo_deletes_inside_maintenance(
    conn: psycopg.Connection, world: World
) -> None:
    before = state(conn, world.demo.user_id)
    with demo_maintenance(conn):
        error = refused(conn, "delete from public.datasets where id = %s", (world.demo.dataset_id,))
        assert "demo datasets cannot be deleted" in str(error.diag.message_primary)
        error = refused(
            conn, "delete from public.dataset_versions where id = %s", (world.demo.version_id,)
        )
        assert "demo dataset versions cannot be deleted" in str(error.diag.message_primary)
    assert state(conn, world.demo.user_id) == before


def test_truncate_is_refused_while_a_demo_exists(conn: psycopg.Connection, world: World) -> None:
    # Check the trigger first: without it, no TRUNCATE runs at all.
    truncate = {
        table: enabled
        for table, tgtype, enabled in guard_triggers(conn).values()
        if tgtype & 32 and tgtype & 2 and not tgtype & 1
    }
    assert set(truncate) == set(GUARDED)
    assert all(enabled != "D" for enabled in truncate.values()), truncate
    conn.execute("select set_config('lock_timeout', '2s', true)")
    # A savepoint rolled back at once: the table lock ends with it.
    refused_by_011(conn, "truncate public.dataset_columns")


# ----- the hatch belongs to one transaction and never to a browser role -----


def _flag_statement(account: Account) -> tuple[str, tuple[Any, ...]]:
    return "update public.datasets set is_demo = true where id = %s", (account.dataset_id,)


def test_a_hatch_from_an_earlier_transaction_does_not_open_the_next(
    conn: psycopg.Connection,
) -> None:
    conn.execute(f"select set_config('{HATCH}', pg_current_xact_id()::text, true)")
    first = conn.execute("select pg_current_xact_id()::text").fetchone()
    conn.rollback()  # transaction 1 ends; nothing of it is committed
    # Transaction 2 uses a new, unflagged dataset of its own (it cannot see transaction 1's).
    account = seed_account(conn, history=False)
    second = conn.execute("select pg_current_xact_id()::text").fetchone()
    assert first != second
    assert hatch_value(conn) in (None, "")
    refused_by_011(conn, *_flag_statement(account))
    with savepoint(conn), demo_maintenance(conn):  # control: this transaction's own hatch
        assert conn.execute(*_flag_statement(account)).rowcount == 1


def test_a_session_level_hatch_with_another_id_is_refused(conn: psycopg.Connection) -> None:
    account = seed_account(conn, history=False)
    try:
        # The session-level form, with a value that is not this transaction's id. Never
        # committed: the rollback below also undoes this setting.
        conn.execute(
            f"select set_config('{HATCH}', (pg_current_xact_id()::text::bigint - 1)::text, false)"
        )
        refused_by_011(conn, *_flag_statement(account))
    finally:
        conn.rollback()
    assert hatch_value(conn) in (None, "")


def test_a_browser_role_that_sets_the_hatch_is_still_refused(
    conn: psycopg.Connection, world: World
) -> None:
    with as_role(conn, "authenticated", world.demo):
        conn.execute(f"select set_config('{HATCH}', pg_current_xact_id()::text, true)")
        refused_by_011(conn, PROFILE_UPDATE, ("Changed by a browser", world.demo.profile_id))
    with demo_maintenance(conn), as_role(conn, "authenticated", world.demo):
        # Opened by the service connection, then used by a browser role: still refused.
        refused_by_011(conn, PROFILE_UPDATE, ("Changed by a browser", world.demo.profile_id))
    name = conn.execute(
        "select business_name from public.business_profiles where id = %s",
        (world.demo.profile_id,),
    ).fetchone()
    assert name == ("Test shop",)


def test_a_browser_request_through_a_definer_function_is_still_refused(
    conn: psycopg.Connection, world: World
) -> None:
    """Inside a SECURITY DEFINER function (or a foreign-key cascade) current_user is the owner,
    but the session's role setting is still the browser's: the hatch stays shut. The function
    exists only inside this rolled-back transaction."""
    name = sql.Identifier(f"guard_probe_{uuid.uuid4().hex}")
    conn.execute(
        sql.SQL(
            "create function public.{}(p uuid) returns void language sql security definer"
            " set search_path = '' as"
            " $$ update public.business_profiles set business_name = 'Probe' where id = p $$"
        ).format(name)
    )
    conn.execute(sql.SQL("grant execute on function public.{}(uuid) to authenticated").format(name))
    call = sql.SQL("select public.{}(%s)").format(name).as_string(conn)
    with demo_maintenance(conn):
        with savepoint(conn):  # control: the service connection may, with the hatch open
            conn.execute(call, (world.demo.profile_id,))
        with as_role(conn, "authenticated", world.demo):
            refused_by_011(conn, call, (world.demo.profile_id,))
    name_now = conn.execute(
        "select business_name from public.business_profiles where id = %s",
        (world.demo.profile_id,),
    ).fetchone()
    assert name_now == ("Test shop",)


def test_the_demo_account_cannot_insert_a_new_demo_profile(
    conn: psycopg.Connection, world: World
) -> None:
    """Widened D from a browser: the demo profile was removed (in maintenance), and the demo
    account may not insert a new one, which the API would read for the demo."""
    with demo_maintenance(conn):
        conn.execute("delete from public.business_profiles where id = %s", (world.demo.profile_id,))
    insert = "insert into public.business_profiles (user_id, business_name) values (%s, 'New')"
    with as_role(conn, "authenticated", world.no_profile):  # control: an own first profile
        assert conn.execute(insert, (world.no_profile.user_id,)).rowcount == 1
    with as_role(conn, "authenticated", world.demo):
        refused_by_011(conn, insert, (world.demo.user_id,))
    left = conn.execute(
        "select count(*) from public.business_profiles where user_id = %s", (world.demo.user_id,)
    ).fetchone()
    assert left == (0,)


def test_td100_demo_account_cannot_change_the_demo_profile(
    conn: psycopg.Connection, world: World
) -> None:
    """TD-100 gap 1, closed: the inversion of the known-gap test of step 7.1 PR B."""
    with as_role(conn, "authenticated", world.stranger):  # control: an own profile
        changed = conn.execute(PROFILE_UPDATE, ("Changed", world.stranger.profile_id)).rowcount
        assert changed == 1
    with as_role(conn, "authenticated", world.demo):
        refused_by_011(conn, PROFILE_UPDATE, ("Changed by a browser", world.demo.profile_id))
    name = conn.execute(
        "select business_name from public.business_profiles where id = %s",
        (world.demo.profile_id,),
    ).fetchone()
    assert name == ("Test shop",)


# ----- what the guard must not break -----


def test_a_guest_uses_the_demo_as_before(conn: psycopg.Connection) -> None:
    guest, run_id, (demo, cid) = answered(conn, demo=True)  # question, run, answer on a demo
    owner = conn.execute(
        "select user_id from public.datasets where id = %s", (demo.dataset_id,)
    ).fetchone()
    assert owner is not None
    before = state(conn, owner[0])
    assert hatch_value(conn) in (None, "")
    assert save_insight(conn, user_id=guest, run_id=run_id, title="Demo", note=None) is not None
    assert save_rating(conn, user_id=guest, run_id=run_id, rating=1, comment=None) is not None
    assert rename_conversation(conn, user_id=guest, conversation_id=cid, title="Mine")
    assert delete_conversation(conn, user_id=guest, conversation_id=cid)
    assert state(conn, owner[0]) == before


def test_ordinary_users_are_not_affected(conn: psycopg.Connection, world: World) -> None:
    with as_role(conn, "authenticated", world.no_profile):
        inserted = conn.execute(
            "insert into public.business_profiles (user_id, business_name) values (%s, 'Mine')",
            (world.no_profile.user_id,),
        ).rowcount
        assert inserted == 1
    with as_role(conn, "authenticated", world.owner):
        assert conn.execute(PROFILE_UPDATE, ("Mine", world.owner.profile_id)).rowcount == 1
    with as_role(conn, "authenticated", world.guest, anonymous=True):
        assert conn.execute(PROFILE_UPDATE, ("Mine", world.guest.profile_id)).rowcount == 0
    # The API's own-dataset writes.
    user = new_user(conn)
    new = register(conn, user)
    ref = get_owned_dataset(conn, user_id=user, dataset_id=new.dataset_id)
    assert ref is not None
    update_columns(
        conn, user_id=user, version=ref, updates=[ColumnUpdate(column_name="category", unit="n")]
    )
    assert create_prepared_version(conn, user_id=user, new=new_version(user, ref)) is not None
    assert delete_dataset(conn, user_id=user, dataset_id=new.dataset_id) is not None
    # Deleting a registered user with a profile and a dataset.
    other = seed_account(conn)
    assert conn.execute("delete from auth.users where id = %s", (other.user_id,)).rowcount == 1


def test_the_demo_account_still_cannot_be_deleted(conn: psycopg.Connection, world: World) -> None:
    before = state(conn, world.demo.user_id)
    error = refused(conn, "delete from auth.users where id = %s", (world.demo.user_id,))
    assert "demo" in str(error.diag.message_primary)
    assert state(conn, world.demo.user_id) == before
    still = conn.execute(
        "select count(*) from auth.users where id = %s", (world.demo.user_id,)
    ).fetchone()
    assert still == (1,)


def test_deleting_a_guest_with_demo_history_works(conn: psycopg.Connection, world: World) -> None:
    before = state(conn, world.demo.user_id)
    history = demo_history(conn, world, anonymous=True)
    deleted = conn.execute("delete from auth.users where id = %s", (history.user_id,)).rowcount
    assert deleted == 1
    gone = conn.execute(
        "select count(*) from public.conversations where id = %s", (history.conversation_id,)
    ).fetchone()
    assert gone == (0,)
    assert state(conn, world.demo.user_id) == before


def test_the_guest_purge_works_with_the_guard(conn: psycopg.Connection, world: World) -> None:
    purge = conn.execute("select to_regprocedure('ops.purge_guest_users()')").fetchone()
    if purge is None or purge[0] is None:
        pytest.skip("migration 002 (ops.purge_guest_users) is not applied (step 7.2)")
    before = state(conn, world.demo.user_id)
    history = demo_history(conn, world, anonymous=True)
    conn.execute(
        "update auth.users set created_at = now() - interval '3 days' where id = %s",
        (history.user_id,),
    )
    conn.execute("select ops.purge_guest_users()")  # rolled back with the test
    left = conn.execute("select count(*) from auth.users where id = %s", (history.user_id,))
    assert left.fetchone() == (0,)
    assert state(conn, world.demo.user_id) == before


# ----- the seed script's final step -----


def test_the_seed_final_step_works_and_closes_the_hatch(conn: psycopg.Connection) -> None:
    user_id, _ = new_seed_user(conn)
    final_step(conn, user_id, version_1(conn, user_id))
    (demo,) = demo_repo.account_datasets(conn, user_id=user_id)
    assert demo.is_demo
    assert hatch_value(conn) == ""


def test_the_demo_flag_without_the_hatch_is_refused(conn: psycopg.Connection) -> None:
    user_id, _ = new_seed_user(conn)
    dataset_id = version_1(conn, user_id)
    (d,) = demo_repo.account_datasets(conn, user_id=user_id)
    assert d.version_id is not None
    with savepoint(conn), pytest.raises(psycopg.Error) as caught:
        demo_repo.set_demo_flag(
            conn, user_id=user_id, dataset_id=dataset_id, version_id=d.version_id, name="x"
        )
    assert caught.value.sqlstate == "P0001"
    assert caught.value.diag.message_detail == DETAIL
