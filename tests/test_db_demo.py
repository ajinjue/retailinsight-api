"""The demo cannot be changed, and one person's history on it stays theirs (step 7.1 PR B).

Runs on the development database (marker db). Every test runs inside one transaction that is
always rolled back. It works only on the test's own users and its own test demo (a dataset
flagged inside that transaction and never committed), and every assertion filters by id, so
the tests pass whether or not the real demo exists and never change it.

Each refusal can fail:
- Rule A: where the caller may do the thing on their own data, a control runs the same
  statement or function there and changes exactly one row; the demo case then changes no row
  and the row is unchanged.
- Rule B: where a browser role may never do it, the statement fails with SQLSTATE 42501
  exactly, and the catalog confirms the role has no such privilege (so the 42501 comes from
  the missing grant, not from another check). Storage is the exception: Supabase grants the
  browser roles every table privilege on storage.objects and relies on RLS with no policies,
  so those tests check RLS and the absence of a browser policy instead.

The owner runs these: `uv run --env-file .env pytest -q -m db tests/test_db_demo.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest

from app.db.repositories.conversations import (
    delete_conversation,
    get_owned_conversation,
    rename_conversation,
)
from app.db.repositories.datasets import (
    UnknownColumnError,
    delete_dataset,
    get_owned_dataset,
    get_readable_dataset,
    update_columns,
)
from app.db.repositories.feedback import delete_rating, get_answered_run, save_rating
from app.db.repositories.insights import InsightUpdate, delete_insight, get_insight, update_insight
from app.db.repositories.messages import (
    NewQuestion,
    QuestionCaps,
    claim_question,
)
from app.schemas.datasets import ColumnUpdate
from tests.test_db_datasets import make_demo, register
from tests.test_db_security import (
    TEST_DATABASE_URL,
    Account,
    World,
    as_role,
    ids_visible,
    new_user,
    savepoint,
    seed_account,
)
from tests.test_db_security import conn as conn  # noqa: F401 - fixture
from tests.test_db_security import world as world  # noqa: F401 - fixture

pytestmark = pytest.mark.db

BROWSER_CALLERS = ("anon", "guest", "registered", "demo_account")
HISTORY = ("conversations", "messages", "analysis_runs", "saved_insights", "answer_feedback")


@contextmanager
def browser(conn: psycopg.Connection, world: World, caller: str) -> Iterator[psycopg.Connection]:
    """A browser request as PostgREST would make it, undone afterwards."""
    if caller == "anon":
        with as_role(conn, "anon") as c:
            yield c
    elif caller == "guest":
        with as_role(conn, "authenticated", world.guest, anonymous=True) as c:
            yield c
    elif caller == "registered":
        with as_role(conn, "authenticated", world.stranger) as c:
            yield c
    else:  # the demo account itself: a registered user who owns the demo rows
        with as_role(conn, "authenticated", world.demo) as c:
            yield c


def role_of(caller: str) -> str:
    return "anon" if caller == "anon" else "authenticated"


def privileged(conn: psycopg.Connection, role: str, table: str, privilege: str) -> bool:
    """Whether the role holds the privilege on the table or on any of its columns."""
    query = (
        "select has_any_column_privilege(%s, %s, %s)"
        if privilege in {"INSERT", "UPDATE", "SELECT"}
        else "select has_table_privilege(%s, %s, %s)"
    )
    row = conn.execute(query, (role, f"public.{table}", privilege)).fetchone()
    return bool(row and row[0])


def expect_42501(conn: psycopg.Connection, statement: str, params: tuple[Any, ...]) -> None:
    with pytest.raises(psycopg.Error) as caught:
        conn.execute(statement, params)
    assert caught.value.sqlstate == "42501", caught.value.sqlstate


def demo_ids(world: World) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    demo = world.demo
    assert demo.dataset_id and demo.version_id and demo.column_id and demo.profile_id
    return demo.dataset_id, demo.version_id, demo.column_id, demo.profile_id


def own_ids(account: Account) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    assert account.dataset_id and account.version_id and account.column_id
    return account.dataset_id, account.version_id, account.column_id


# ----- Rule B: browser tokens can never write the demo's dataset rows -----


def write_cases(world: World) -> list[tuple[str, str, str, tuple[Any, ...]]]:
    """(table, privilege, statement, params) for every way to change the demo's rows."""
    demo, demo_version, demo_column, _ = demo_ids(world)
    own, own_version, own_column = own_ids(world.owner)
    return [
        ("datasets", "DELETE", "delete from public.datasets where id = %s", (demo,)),
        ("datasets", "UPDATE", "update public.datasets set name = 'x' where id = %s", (demo,)),
        ("datasets", "UPDATE", "update public.datasets set is_demo = false where id = %s", (demo,)),
        (
            "datasets",
            "UPDATE",
            "update public.datasets set business_profile_id = null where id = %s",
            (demo,),
        ),
        (
            "datasets",
            "UPDATE",
            "update public.datasets set current_version_id = %s where id = %s",
            (demo_version, demo),
        ),
        (
            "dataset_versions",
            "INSERT",
            "insert into public.dataset_versions (id, dataset_id, version_no, kind, status)"
            " values (%s, %s, 99, 'prepared', 'ready')",
            (uuid.uuid4(), demo),
        ),
        (
            "dataset_versions",
            "DELETE",
            "delete from public.dataset_versions where id = %s",
            (demo_version,),
        ),
        (  # move the demo's version out
            "dataset_versions",
            "UPDATE",
            "update public.dataset_versions set dataset_id = %s where id = %s",
            (own, demo_version),
        ),
        (  # move another dataset's version in
            "dataset_versions",
            "UPDATE",
            "update public.dataset_versions set dataset_id = %s where id = %s",
            (demo, own_version),
        ),
        (
            "dataset_columns",
            "INSERT",
            "insert into public.dataset_columns (dataset_version_id, position, column_name,"
            " inferred_type) values (%s, 99, 'added', 'string')",
            (demo_version,),
        ),
        (
            "dataset_columns",
            "UPDATE",
            "update public.dataset_columns set confirmed_role = 'other' where id = %s",
            (demo_column,),
        ),
        (
            "dataset_columns",
            "UPDATE",
            "update public.dataset_columns set description = 'x' where id = %s",
            (demo_column,),
        ),
        (
            "dataset_columns",
            "DELETE",
            "delete from public.dataset_columns where id = %s",
            (demo_column,),
        ),
        (  # move the demo's column out
            "dataset_columns",
            "UPDATE",
            "update public.dataset_columns set dataset_version_id = %s where id = %s",
            (own_version, demo_column),
        ),
        (  # move another version's column in
            "dataset_columns",
            "UPDATE",
            "update public.dataset_columns set dataset_version_id = %s where id = %s",
            (demo_version, own_column),
        ),
    ]


@pytest.mark.parametrize("caller", BROWSER_CALLERS)
def test_a_browser_token_cannot_change_the_demos_dataset_rows(
    conn: psycopg.Connection, world: World, caller: str
) -> None:
    for table, privilege, statement, params in write_cases(world):
        assert not privileged(conn, role_of(caller), table, privilege), (table, privilege)
        with browser(conn, world, caller):
            expect_42501(conn, statement, params)
    demo, version, column, _ = demo_ids(world)
    row = conn.execute(
        "select d.name, d.is_demo, d.current_version_id, c.dataset_version_id, c.description"
        " from public.datasets d, public.dataset_columns c where d.id = %s and c.id = %s",
        (demo, column),
    ).fetchone()
    assert row == ("sales", True, version, version, None)


# ----- the demo's business profile -----

PROFILE_UPDATE = "update public.business_profiles set business_name = %s where id = %s"
PROFILE_NAME = "select business_name from public.business_profiles where id = %s"


def update_profile(conn: psycopg.Connection, profile_id: uuid.UUID) -> tuple[int, Any]:
    """(rows changed, the name the same caller reads afterwards)."""
    changed = conn.execute(PROFILE_UPDATE, ("Changed by a browser", profile_id)).rowcount
    return changed, conn.execute(PROFILE_NAME, (profile_id,)).fetchone()


def test_anon_has_no_grant_on_any_profile(conn: psycopg.Connection, world: World) -> None:
    *_, demo_profile = demo_ids(world)
    for privilege in ("INSERT", "UPDATE", "DELETE"):
        assert not privileged(conn, "anon", "business_profiles", privilege), privilege
    with browser(conn, world, "anon"):
        expect_42501(conn, PROFILE_UPDATE, ("x", demo_profile))
    with browser(conn, world, "anon"):
        expect_42501(conn, "delete from public.business_profiles where id = %s", (demo_profile,))


@pytest.mark.parametrize("caller", ["guest", "registered", "demo_account"])
def test_no_browser_token_can_delete_the_demos_profile(
    conn: psycopg.Connection, world: World, caller: str
) -> None:
    *_, demo_profile = demo_ids(world)
    assert not privileged(conn, "authenticated", "business_profiles", "DELETE")
    with browser(conn, world, caller):
        expect_42501(conn, "delete from public.business_profiles where id = %s", (demo_profile,))


def test_a_guest_cannot_change_the_demos_profile(conn: psycopg.Connection, world: World) -> None:
    *_, demo_profile = demo_ids(world)
    assert world.guest.profile_id and world.stranger.profile_id
    # The column grant exists for every signed-in user; RLS decides.
    assert privileged(conn, "authenticated", "business_profiles", "UPDATE")
    with browser(conn, world, "registered"):  # control: the statement works on an own row
        assert update_profile(conn, world.stranger.profile_id) == (1, ("Changed by a browser",))
    with browser(conn, world, "guest"):  # guests may not edit even their own profile
        assert update_profile(conn, world.guest.profile_id) == (0, ("Test shop",))
    with browser(conn, world, "guest"):
        assert update_profile(conn, demo_profile) == (0, ("Test shop",))


def test_another_registered_user_cannot_change_the_demos_profile(
    conn: psycopg.Connection, world: World
) -> None:
    *_, demo_profile = demo_ids(world)
    assert world.stranger.profile_id
    with browser(conn, world, "registered"):  # control
        assert update_profile(conn, world.stranger.profile_id) == (1, ("Changed by a browser",))
    with browser(conn, world, "registered"):
        assert update_profile(conn, demo_profile) == (0, ("Test shop",))


def test_known_gap_td100_demo_account_can_change_the_demo_profile(
    conn: psycopg.Connection, world: World
) -> None:
    """Documents TD-100 (open): bp_update lets the demo account, a registered user, edit its
    own profile, which is the demo's profile every demo user's AI reads. This test pins
    today's behaviour. When the TD-100 guard lands, invert it: the update raises the guard's
    own SQLSTATE and message (a trigger refuses with an error, it does not change 0 rows), the
    row is unchanged, and the control stays: a registered user's own profile update still
    changes 1 row."""
    *_, demo_profile = demo_ids(world)
    with browser(conn, world, "demo_account"):
        assert update_profile(conn, demo_profile) == (1, ("Changed by a browser",))
    # The browser request was rolled back.
    assert conn.execute(PROFILE_NAME, (demo_profile,)).fetchone() == ("Test shop",)


# ----- Storage and RPC -----


def test_the_bucket_is_private_and_no_storage_policy_admits_a_browser_role(
    conn: psycopg.Connection,
) -> None:
    assert conn.execute("select public from storage.buckets where id = 'datasets'").fetchone() == (
        False,
    )
    rls = conn.execute(
        "select relname, relrowsecurity from pg_class"
        " where oid in ('storage.objects'::regclass, 'storage.buckets'::regclass)"
        " order by relname"
    ).fetchall()
    assert rls == [("buckets", True), ("objects", True)]
    policies = conn.execute(
        "select tablename, policyname from pg_policies where schemaname = 'storage'"
        " and roles && array['public', 'anon', 'authenticated']::name[]"
    ).fetchall()
    assert policies == []


@pytest.mark.parametrize("caller", BROWSER_CALLERS)
def test_a_browser_token_cannot_reach_the_demos_files(
    conn: psycopg.Connection, world: World, caller: str
) -> None:
    demo, *_ = demo_ids(world)
    folder = f"{world.demo.user_id}/{demo}/"
    name = folder + "versions/test.parquet"
    conn.execute(  # a file row as the Storage API writes it (rolled back with the test)
        "insert into storage.objects (bucket_id, name) values ('datasets', %s)", (name,)
    )
    select = "select count(*) from storage.objects where bucket_id = 'datasets' and name = %s"
    update = (
        "update storage.objects set metadata = '{}'::jsonb"
        " where bucket_id = 'datasets' and name = %s"
    )
    with savepoint(conn):  # control: the service connection sees and changes it
        assert conn.execute(select, (name,)).fetchone() == (1,)
        assert conn.execute(update, (name,)).rowcount == 1
    with browser(conn, world, caller):
        assert conn.execute(select, (name,)).fetchone() == (0,)
        assert conn.execute(update, (name,)).rowcount == 0
    with browser(conn, world, caller):
        # On dev the refusal comes from RLS on storage.objects (its only triggers are
        # protect_objects_delete and update_objects_updated_at, checked 2026-12-27); a newer
        # Storage with a prefixes trigger would refuse with 42501 as well.
        expect_42501(
            conn,
            "insert into storage.objects (bucket_id, name) values ('datasets', %s)",
            (folder + "versions/planted.parquet",),
        )


def test_browser_roles_can_call_only_the_two_invoker_helpers(conn: psycopg.Connection) -> None:
    rows = conn.execute(
        "select p.proname, p.prosecdef from pg_proc p"
        " join pg_namespace n on n.oid = p.pronamespace"
        " where n.nspname = 'public' and (has_function_privilege('anon', p.oid, 'execute')"
        " or has_function_privilege('authenticated', p.oid, 'execute'))"
        " order by p.proname"
    ).fetchall()
    assert rows == [("is_guest", False), ("text_items_ok", False)]


# ----- Rule A: the API's repository functions, as the demo account -----


def test_the_demo_account_cannot_change_the_demo_through_the_repositories(
    conn: psycopg.Connection,
) -> None:
    account = new_user(conn)
    own, demo = register(conn, account), register(conn, account)
    make_demo(conn, demo)
    update = [ColumnUpdate(column_name="category", description="Changed")]
    describe = (
        "select description from public.dataset_columns"
        " where dataset_version_id = %s and column_name = 'category'"
    )

    # Control: the same calls on the account's own non-demo dataset work.
    ref = get_owned_dataset(conn, user_id=account, dataset_id=own.dataset_id)
    assert ref is not None
    update_columns(conn, user_id=account, version=ref, updates=update)
    assert conn.execute(describe, (own.version_id,)).fetchone() == ("Changed",)
    with savepoint(conn):
        assert delete_dataset(conn, user_id=account, dataset_id=own.dataset_id) is not None

    # The demo: nothing to lock, change or delete, even for its owner.
    before = conn.execute(
        "select row_to_json(d)::text from public.datasets d where id = %s", (demo.dataset_id,)
    ).fetchone()
    assert get_owned_dataset(conn, user_id=account, dataset_id=demo.dataset_id) is None
    assert delete_dataset(conn, user_id=account, dataset_id=demo.dataset_id) is None
    # A readable ref to the demo (as any reader gets) still cannot be used to change columns.
    readable = get_readable_dataset(conn, user_id=account, dataset_id=demo.dataset_id)
    assert readable is not None
    with savepoint(conn), pytest.raises(UnknownColumnError):
        update_columns(conn, user_id=account, version=readable, updates=update)
    assert conn.execute(describe, (demo.version_id,)).fetchone() == (None,)
    after = conn.execute(
        "select row_to_json(d)::text from public.datasets d where id = %s", (demo.dataset_id,)
    ).fetchone()
    assert after == before


# ----- one person's history on the demo is theirs alone -----


@dataclass(frozen=True)
class History:
    user_id: uuid.UUID
    anonymous: bool
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    message_ids: tuple[uuid.UUID, uuid.UUID]
    insight_id: uuid.UUID
    feedback_id: uuid.UUID

    def ids(self, table: str) -> set[uuid.UUID]:
        return {
            "conversations": {self.conversation_id},
            "messages": set(self.message_ids),
            "analysis_runs": {self.run_id},
            "saved_insights": {self.insight_id},
            "answer_feedback": {self.feedback_id},
        }[table]


def demo_history(conn: psycopg.Connection, world: World, *, anonymous: bool) -> History:
    """A user with a conversation, a question, an answer, a run, an insight and a rating on
    the test demo."""
    demo, version, *_ = demo_ids(world)
    user = new_user(conn, anonymous=anonymous)
    cid, run, question, answer, insight, feedback = (uuid.uuid4() for _ in range(6))
    conn.execute(
        "insert into public.conversations (id, user_id, dataset_id) values (%s, %s, %s)",
        (cid, user, demo),
    )
    conn.execute(
        "insert into public.analysis_runs (id, conversation_id, user_id, dataset_version_id,"
        " tool_name, status) values (%s, %s, %s, %s, 'aggregate_metric', 'success')",
        (run, cid, user, version),
    )
    conn.execute(
        "insert into public.messages (id, conversation_id, user_id, role, content,"
        " client_message_id) values (%s, %s, %s, 'user', 'What were sales?', %s)",
        (question, cid, user, uuid.uuid4()),
    )
    conn.execute(
        "insert into public.messages (id, conversation_id, user_id, role, content,"
        " analysis_run_id, answer_json) values (%s, %s, %s, 'assistant', 'Sales.', %s,"
        ' \'{"kind": "answer"}\')',
        (answer, cid, user, run),
    )
    conn.execute(
        "insert into public.saved_insights (id, user_id, analysis_run_id, title, answer_json,"
        " dataset_id) values (%s, %s, %s, 'Sales', '{\"kind\": \"answer\"}', %s)",
        (insight, user, run, demo),
    )
    conn.execute(
        "insert into public.answer_feedback (id, analysis_run_id, user_id, rating)"
        " values (%s, %s, %s, 1)",
        (feedback, run, user),
    )
    return History(user, anonymous, cid, run, (question, answer), insight, feedback)


def test_each_persons_demo_history_is_visible_only_to_them(
    conn: psycopg.Connection, world: World
) -> None:
    people = [
        demo_history(conn, world, anonymous=True),
        demo_history(conn, world, anonymous=True),
        demo_history(conn, world, anonymous=False),
    ]
    for table in HISTORY:
        everyone = set().union(*(p.ids(table) for p in people))
        for person in people:
            account = Account(person.user_id)
            with as_role(conn, "authenticated", account, anonymous=person.anonymous):
                assert ids_visible(conn, table, everyone) == person.ids(table), table
        # The demo account sees none of it either.
        with as_role(conn, "authenticated", world.demo):
            assert ids_visible(conn, table, everyone) == set(), table


def test_the_repositories_refuse_another_persons_demo_history(
    conn: psycopg.Connection, world: World
) -> None:
    mine, theirs = (demo_history(conn, world, anonymous=True) for _ in range(2))
    pin = InsightUpdate(fields=frozenset({"pinned"}), pinned=True)

    def attempts(user: uuid.UUID, target: History) -> list[bool]:
        """True for each call that found the target (all inside a savepoint)."""
        with savepoint(conn):
            return [
                get_owned_conversation(conn, user_id=user, conversation_id=target.conversation_id)
                is not None,
                rename_conversation(
                    conn, user_id=user, conversation_id=target.conversation_id, title="Mine"
                )
                is not None,
                get_answered_run(conn, user_id=user, run_id=target.run_id) is not None,
                save_rating(conn, user_id=user, run_id=target.run_id, rating=-1, comment=None)
                is not None,
                delete_rating(conn, user_id=user, run_id=target.run_id),
                get_insight(conn, user_id=user, insight_id=target.insight_id) is not None,
                update_insight(conn, user_id=user, insight_id=target.insight_id, update=pin)
                is not None,
                delete_insight(conn, user_id=user, insight_id=target.insight_id),
                delete_conversation(conn, user_id=user, conversation_id=target.conversation_id),
            ]

    assert attempts(mine.user_id, mine) == [True] * 9  # control: one's own history
    assert attempts(mine.user_id, theirs) == [False] * 9
    for table in HISTORY:  # the other person's rows are all still there
        assert ids_visible(conn, table, theirs.ids(table)) == theirs.ids(table)


def test_a_guest_lists_the_demo_and_nothing_of_other_users(
    conn: psycopg.Connection, world: World
) -> None:
    demo, *_ = demo_ids(world)
    others = {a.dataset_id for a in (world.owner, world.stranger)}
    with browser(conn, world, "guest"):
        listed = conn.execute(
            "select id, is_demo, user_id = %s from public.datasets", (world.guest.user_id,)
        ).fetchall()
    ids = {row[0] for row in listed}
    assert demo in ids and not ids & others
    assert all(is_demo or own for _, is_demo, own in listed)  # the real demo may be listed too


# ----- the guest's daily cap in the claim statement -----


def test_the_claim_refuses_a_guest_at_15_and_writes_nothing(
    conn: psycopg.Connection, world: World
) -> None:
    demo, *_ = demo_ids(world)
    guest = new_user(conn, anonymous=True)
    cid = uuid.uuid4()
    conn.execute(
        "insert into public.conversations (id, user_id, dataset_id) values (%s, %s, %s)",
        (cid, guest, demo),
    )
    conn.execute(  # 14 questions already asked today (the database's UTC day)
        "insert into public.usage_counters (user_id, usage_date, questions)"
        " values (%s, (now() at time zone 'utc')::date, 14)",
        (guest,),
    )
    caps = QuestionCaps(user=15, total=10**9)
    counted = "select questions from public.usage_counters where user_id = %s"
    asked = "select count(*) from public.messages where conversation_id = %s"

    fifteenth = claim_question(
        conn, user_id=guest, question=NewQuestion(cid, uuid.uuid4(), "q?"), reclaim=None, caps=caps
    )
    assert fifteenth.claim is not None  # control: the 15th question is claimed and counted
    assert conn.execute(counted, (guest,)).fetchone() == (15,)
    assert conn.execute(asked, (cid,)).fetchone() == (1,)

    sixteenth = claim_question(
        conn, user_id=guest, question=NewQuestion(cid, uuid.uuid4(), "q?"), reclaim=None, caps=caps
    )
    assert sixteenth.claim is None and sixteenth.refused == "user"
    assert conn.execute(counted, (guest,)).fetchone() == (15,)
    assert conn.execute(asked, (cid,)).fetchone() == (1,)


def test_the_test_world_never_commits_a_demo(conn: psycopg.Connection) -> None:
    """The flagged test demo exists only inside the transaction: a second connection cannot
    see it (the real demo, if any, is not touched or required)."""
    account = seed_account(conn, demo=True, history=False)
    assert TEST_DATABASE_URL
    other = psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, connect_timeout=5)
    try:
        row = other.execute(
            "select count(*) from public.datasets where id = %s", (account.dataset_id,)
        ).fetchone()
        assert row == (0,)
    finally:
        other.close()
