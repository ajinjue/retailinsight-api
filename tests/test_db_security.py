"""Row Level Security, privileges and schema constraints on the development database.

Covers TD-001 to TD-005, TD-007, TD-008, TD-010, TD-015 and TD-016 (docs/tech-debt.md). Every
test runs inside one transaction that is always rolled back: the test creates its own users and
rows, nothing is ever committed, and the only rows it reads or changes are its own (rows from
other users or the real demo are filtered out by id). Browser roles are simulated the way
PostgREST does it: SET LOCAL ROLE plus request.jwt.claims. Each simulated request runs in a
savepoint that is rolled back, so the role and any write end with it.

All tests are marked db and need TEST_DATABASE_URL (the owner runs
`uv run --env-file .env pytest -q -m db`); they are skipped otherwise.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
import pytest
from psycopg import errors as pg_errors
from psycopg import sql

from app.db.repositories.demo import demo_maintenance

pytestmark = pytest.mark.db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

# API-owned tables, each with a column that is safe to name in an UPDATE.
API_OWNED_TABLES = {
    "datasets": "name",
    "dataset_versions": "status",
    "dataset_columns": "description",
    "conversations": "title",
    "analysis_runs": "status",
    "messages": "content",
    "saved_insights": "title",
    "usage_counters": "questions",
    "answer_feedback": "comment",
}
# Tables whose rows belong to one user through a user_id column, keyed by the table's row id.
USER_HISTORY_TABLES = (
    "conversations",
    "analysis_runs",
    "messages",
    "saved_insights",
    "answer_feedback",
)


@dataclass(frozen=True)
class Account:
    user_id: uuid.UUID
    profile_id: uuid.UUID | None = None
    dataset_id: uuid.UUID | None = None
    version_id: uuid.UUID | None = None
    column_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    message_ids: tuple[uuid.UUID, ...] = ()
    insight_id: uuid.UUID | None = None
    feedback_id: uuid.UUID | None = None

    def history_ids(self, table: str) -> set[uuid.UUID]:
        ids: dict[str, set[uuid.UUID | None]] = {
            "conversations": {self.conversation_id},
            "analysis_runs": {self.run_id},
            "messages": set(self.message_ids),
            "saved_insights": {self.insight_id},
            "answer_feedback": {self.feedback_id},
        }
        return {i for i in ids[table] if i is not None}


@dataclass(frozen=True)
class World:
    owner: Account
    stranger: Account
    guest: Account
    demo: Account
    no_profile: Account


# ----- connection and helpers -----


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    connection = psycopg.connect(
        TEST_DATABASE_URL, prepare_threshold=None, connect_timeout=5, autocommit=False
    )
    try:
        connection.execute("select set_config('statement_timeout', '10000', true)")
        yield connection
    finally:
        connection.rollback()  # nothing a test creates is ever committed
        connection.close()


@contextmanager
def as_role(
    conn: psycopg.Connection, role: str, user: Account | None = None, *, anonymous: bool = False
) -> Iterator[psycopg.Connection]:
    """Run statements as a browser role (as PostgREST would), then undo the role and writes."""
    claims: dict[str, object] = {"role": role}
    if user is not None:
        claims.update({"sub": str(user.user_id), "is_anonymous": anonymous})
    conn.execute("savepoint browser_request")
    try:
        conn.execute(sql.SQL("set local role {}").format(sql.Identifier(role)))
        conn.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(claims),))
        yield conn
    finally:
        conn.execute("rollback to savepoint browser_request")
        conn.execute("release savepoint browser_request")


@contextmanager
def savepoint(conn: psycopg.Connection) -> Iterator[psycopg.Connection]:
    """Run privileged statements whose effect (or failure) must not leak into the next check."""
    conn.execute("savepoint check_step")
    try:
        yield conn
    finally:
        conn.execute("rollback to savepoint check_step")
        conn.execute("release savepoint check_step")


def ids_visible(conn: psycopg.Connection, table: str, ids: set[uuid.UUID]) -> set[uuid.UUID]:
    query = sql.SQL("select id from public.{} where id = any(%s)").format(sql.Identifier(table))
    return {row[0] for row in conn.execute(query, (list(ids),)).fetchall()}


def new_user(conn: psycopg.Connection, *, anonymous: bool = False) -> uuid.UUID:
    user_id = uuid.uuid4()
    conn.execute("insert into auth.users (id, is_anonymous) values (%s, %s)", (user_id, anonymous))
    return user_id


def seed_account(
    conn: psycopg.Connection, *, anonymous: bool = False, demo: bool = False, history: bool = True
) -> Account:
    """A user with a profile (updated a day ago), a ready dataset version, a column and history.

    A demo account's dataset is built first and flagged last, with the maintenance hatch open
    only for the flag (migration 011 refuses changes to demo rows outside it), so the result is
    the same with or without 011."""
    user_id = new_user(conn, anonymous=anonymous)
    profile_id, dataset_id, version_id, column_id = (uuid.uuid4() for _ in range(4))
    conn.execute(
        "insert into public.business_profiles (id, user_id, business_name, updated_at)"
        " values (%s, %s, 'Test shop', now() - interval '1 day')",
        (profile_id, user_id),
    )
    conn.execute(
        "insert into public.datasets (id, user_id, business_profile_id, name, original_filename,"
        " file_type, status) values (%s, %s, %s, 'sales', 'sales.csv', 'csv', 'ready')",
        (dataset_id, user_id, profile_id),
    )
    conn.execute(
        "insert into public.dataset_versions (id, dataset_id, version_no, kind, status)"
        " values (%s, %s, 1, 'original', 'ready')",
        (version_id, dataset_id),
    )
    conn.execute(
        "update public.datasets set current_version_id = %s where id = %s",
        (version_id, dataset_id),
    )
    conn.execute(
        "insert into public.dataset_columns (id, dataset_version_id, position, column_name,"
        " inferred_type) values (%s, %s, 0, 'revenue', 'number')",
        (column_id, version_id),
    )
    if demo:
        with demo_maintenance(conn):
            conn.execute("update public.datasets set is_demo = true where id = %s", (dataset_id,))
    account = Account(user_id, profile_id, dataset_id, version_id, column_id)
    if not history:
        return account
    conversation_id, run_id, question_id, answer_id, insight_id, feedback_id = (
        uuid.uuid4() for _ in range(6)
    )
    conn.execute(
        "insert into public.conversations (id, user_id, dataset_id) values (%s, %s, %s)",
        (conversation_id, user_id, dataset_id),
    )
    conn.execute(
        "insert into public.analysis_runs (id, conversation_id, user_id, dataset_version_id,"
        " tool_name, status) values (%s, %s, %s, %s, 'kpi_summary', 'success')",
        (run_id, conversation_id, user_id, version_id),
    )
    conn.execute(
        "insert into public.messages (id, conversation_id, user_id, role, content,"
        " client_message_id) values (%s, %s, %s, 'user', 'What were sales?', %s)",
        (question_id, conversation_id, user_id, uuid.uuid4()),
    )
    conn.execute(
        "insert into public.messages (id, conversation_id, user_id, role, content,"
        " analysis_run_id) values (%s, %s, %s, 'assistant', 'Sales were high.', %s)",
        (answer_id, conversation_id, user_id, run_id),
    )
    conn.execute(
        "insert into public.saved_insights (id, user_id, analysis_run_id, title, answer_json,"
        " dataset_id) values (%s, %s, %s, 'Sales', '{\"kind\": \"answer\"}', %s)",
        (insight_id, user_id, run_id, dataset_id),
    )
    conn.execute(
        "insert into public.answer_feedback (id, analysis_run_id, user_id, rating)"
        " values (%s, %s, %s, 1)",
        (feedback_id, run_id, user_id),
    )
    conn.execute(
        "insert into public.usage_counters (user_id, usage_date, questions) values"
        " (%s, date '2026-01-01', 1)",
        (user_id,),
    )
    return Account(
        user_id,
        profile_id,
        dataset_id,
        version_id,
        column_id,
        conversation_id,
        run_id,
        (question_id, answer_id),
        insight_id,
        feedback_id,
    )


@pytest.fixture
def world(conn: psycopg.Connection) -> World:
    return World(
        owner=seed_account(conn),
        stranger=seed_account(conn),
        guest=seed_account(conn, anonymous=True),
        # The demo account is a registered user (db/CLAUDE.md); its dataset is shared read-only.
        demo=seed_account(conn, demo=True, history=False),
        no_profile=Account(new_user(conn)),
    )


# ----- TD-008: RLS is on everywhere; anon reads nothing -----


def public_tables(conn: psycopg.Connection) -> list[tuple[str, bool]]:
    rows = conn.execute(
        "select c.relname, c.relrowsecurity from pg_catalog.pg_class c"
        " join pg_catalog.pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'public' and c.relkind in ('r', 'p') order by c.relname"
    ).fetchall()
    return [(name, rls) for name, rls in rows]


def test_every_public_table_has_row_level_security(conn: psycopg.Connection) -> None:
    tables = public_tables(conn)
    assert {name for name, _ in tables} >= set(API_OWNED_TABLES) | {"business_profiles"}
    assert [name for name, rls in tables if not rls] == []


def test_anon_reads_zero_rows_from_every_public_table(
    conn: psycopg.Connection, world: World
) -> None:
    for table, _ in public_tables(conn):
        query = sql.SQL("select count(*) from public.{}").format(sql.Identifier(table))
        with as_role(conn, "anon"):
            try:
                row = conn.execute(query).fetchone()
            except pg_errors.InsufficientPrivilege:
                continue  # no SELECT grant at all is also "reads nothing"
            assert row == (0,), table


# ----- TD-007 and own-rows isolation: what each signed-in role can read -----


def test_each_user_reads_only_their_own_history(conn: psycopg.Connection, world: World) -> None:
    for table in USER_HISTORY_TABLES:
        mine = world.owner.history_ids(table)
        others = world.stranger.history_ids(table) | world.guest.history_ids(table)
        with as_role(conn, "authenticated", world.owner):
            assert ids_visible(conn, table, mine | others) == mine, table
        with as_role(conn, "authenticated", world.guest, anonymous=True):
            assert ids_visible(conn, table, mine | others) == world.guest.history_ids(table)
    users = [world.owner.user_id, world.stranger.user_id, world.guest.user_id]
    with as_role(conn, "authenticated", world.owner):
        rows = conn.execute(
            "select user_id from public.usage_counters where user_id = any(%s)", (users,)
        ).fetchall()
    assert rows == [(world.owner.user_id,)]


def dataset_ids(account: Account) -> dict[str, uuid.UUID]:
    assert account.profile_id and account.dataset_id and account.version_id
    assert account.column_id
    return {
        "business_profiles": account.profile_id,
        "datasets": account.dataset_id,
        "dataset_versions": account.version_id,
        "dataset_columns": account.column_id,
    }


@pytest.mark.parametrize("reader", ["owner", "guest"])
def test_signed_in_users_read_own_and_demo_data_but_not_others(
    conn: psycopg.Connection, world: World, reader: str
) -> None:
    account: Account = getattr(world, reader)
    others = [a for a in (world.owner, world.stranger, world.guest) if a is not account]
    for table, own_id in dataset_ids(account).items():
        demo_id = dataset_ids(world.demo)[table]
        other_ids = {dataset_ids(other)[table] for other in others}
        with as_role(conn, "authenticated", account, anonymous=reader == "guest"):
            visible = ids_visible(conn, table, {own_id, demo_id} | other_ids)
        assert visible == {own_id, demo_id}, table


# ----- TD-001: browser roles cannot write any API-owned table -----


def write_statements(table: str, column: str) -> list[sql.Composed]:
    t, c = sql.Identifier(table), sql.Identifier(column)
    return [
        sql.SQL("insert into public.{} default values").format(t),
        sql.SQL("update public.{} set {} = {} where true").format(t, c, c),
        sql.SQL("delete from public.{} where true").format(t),
        sql.SQL("truncate public.{}").format(t),
    ]


@pytest.mark.parametrize("table", sorted(API_OWNED_TABLES))
@pytest.mark.parametrize("role", ["authenticated", "anon"])
def test_browser_roles_cannot_write_api_owned_tables(
    conn: psycopg.Connection, world: World, table: str, role: str
) -> None:
    user = world.owner if role == "authenticated" else None
    for statement in write_statements(table, API_OWNED_TABLES[table]):
        with as_role(conn, role, user), pytest.raises(pg_errors.InsufficientPrivilege):
            conn.execute(statement)


def test_owner_cannot_flag_their_dataset_as_demo(conn: psycopg.Connection, world: World) -> None:
    with (
        as_role(conn, "authenticated", world.owner),
        pytest.raises(pg_errors.InsufficientPrivilege),
    ):
        conn.execute(
            "update public.datasets set is_demo = true where id = %s", (world.owner.dataset_id,)
        )
    is_demo = conn.execute(
        "select is_demo from public.datasets where id = %s", (world.owner.dataset_id,)
    ).fetchone()
    assert is_demo == (False,)


@pytest.mark.parametrize("role", ["authenticated", "anon"])
def test_browser_roles_cannot_delete_or_truncate_profiles(
    conn: psycopg.Connection, world: World, role: str
) -> None:
    user = world.owner if role == "authenticated" else None
    for statement in (
        "delete from public.business_profiles where true",
        "truncate public.business_profiles",
    ):
        with as_role(conn, role, user), pytest.raises(pg_errors.InsufficientPrivilege):
            conn.execute(statement)


def test_anon_cannot_insert_or_update_profiles(conn: psycopg.Connection, world: World) -> None:
    with as_role(conn, "anon"), pytest.raises(pg_errors.InsufficientPrivilege):
        conn.execute(
            "insert into public.business_profiles (user_id, business_name) values (%s, 'x')",
            (world.no_profile.user_id,),
        )
    with as_role(conn, "anon"), pytest.raises(pg_errors.InsufficientPrivilege):
        conn.execute("update public.business_profiles set business_name = 'x' where true")


# ----- TD-002: guests cannot write a profile -----


def test_guest_cannot_insert_a_profile(conn: psycopg.Connection) -> None:
    guest = Account(new_user(conn, anonymous=True))
    with (
        as_role(conn, "authenticated", guest, anonymous=True),
        pytest.raises(
            pg_errors.InsufficientPrivilege  # new row violates row-level security policy
        ),
    ):
        conn.execute(
            "insert into public.business_profiles (user_id, business_name) values (%s, 'x')",
            (guest.user_id,),
        )


def test_guest_cannot_update_their_profile(conn: psycopg.Connection, world: World) -> None:
    with as_role(conn, "authenticated", world.guest, anonymous=True):
        updated = conn.execute(
            "update public.business_profiles set business_name = 'Changed' where id = %s",
            (world.guest.profile_id,),
        ).rowcount
    assert updated == 0
    name = conn.execute(
        "select business_name from public.business_profiles where id = %s",
        (world.guest.profile_id,),
    ).fetchone()
    assert name == ("Test shop",)


# ----- TD-003: browsers write only the profile fields of their own profile -----


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("id", "gen_random_uuid()"),
        ("user_id", "gen_random_uuid()"),
        ("updated_at", "now()"),
        ("created_at", "now()"),
    ],
)
def test_profile_key_and_timestamp_columns_cannot_be_updated(
    conn: psycopg.Connection, world: World, column: str, value: str
) -> None:
    statement = sql.SQL("update public.business_profiles set {} = {} where id = %s").format(
        sql.Identifier(column), sql.SQL(value)
    )
    with (
        as_role(conn, "authenticated", world.owner),
        pytest.raises(pg_errors.InsufficientPrivilege),
    ):
        conn.execute(statement, (world.owner.profile_id,))


def test_profile_fields_update_and_bump_updated_at(conn: psycopg.Connection, world: World) -> None:
    query = "select business_name, goals, updated_at from public.business_profiles where id = %s"
    before = conn.execute(query, (world.owner.profile_id,)).fetchone()
    assert before is not None
    with as_role(conn, "authenticated", world.owner):
        updated = conn.execute(
            "update public.business_profiles set business_name = 'New name',"
            " goals = 'Grow online sales', sales_channels = '{online,store}' where id = %s",
            (world.owner.profile_id,),
        ).rowcount
        assert updated == 1
        after = conn.execute(query, (world.owner.profile_id,)).fetchone()
    assert after is not None
    assert after[:2] == ("New name", "Grow online sales")
    assert after[2] > before[2]  # seeded a day ago; the trigger sets now()


def test_user_cannot_update_another_users_profile(conn: psycopg.Connection, world: World) -> None:
    with as_role(conn, "authenticated", world.owner):
        updated = conn.execute(
            "update public.business_profiles set business_name = 'Hijacked' where id = any(%s)",
            ([world.stranger.profile_id, world.demo.profile_id],),
        ).rowcount
    assert updated == 0


def test_user_inserts_only_their_own_profile(conn: psycopg.Connection, world: World) -> None:
    user = world.no_profile
    with as_role(conn, "authenticated", user):
        conn.execute(
            "insert into public.business_profiles (user_id, business_name, sales_channels)"
            " values (%s, 'My shop', '{online}')",
            (user.user_id,),
        )
        rows = conn.execute(
            "select business_name from public.business_profiles where user_id = %s",
            (user.user_id,),
        ).fetchall()
    assert rows == [("My shop",)]
    with as_role(conn, "authenticated", user), pytest.raises(pg_errors.InsufficientPrivilege):
        conn.execute(  # someone else's user_id: refused by bp_insert
            "insert into public.business_profiles (user_id, business_name) values (%s, 'x')",
            (world.stranger.user_id,),
        )
    with as_role(conn, "authenticated", user), pytest.raises(pg_errors.InsufficientPrivilege):
        conn.execute(  # id has no insert grant
            "insert into public.business_profiles (id, user_id, business_name)"
            " values (gen_random_uuid(), %s, 'x')",
            (user.user_id,),
        )


# ----- TD-015: profile list items are validated -----

BAD_ITEMS = [
    pytest.param([""], id="empty"),
    pytest.param(["   "], id="blank"),
    pytest.param(["\t\n"], id="whitespace-controls"),
    pytest.param(["Online\u0007"], id="control-character"),
    pytest.param(["line\nbreak"], id="newline-inside"),
    pytest.param(["Online", None], id="null-item"),
    pytest.param(["x" * 81], id="81-characters"),
]


@pytest.mark.parametrize("items", BAD_ITEMS)
@pytest.mark.parametrize("column", ["sales_channels", "product_categories"])
def test_invalid_profile_list_items_are_rejected(
    conn: psycopg.Connection, world: World, column: str, items: list[str | None]
) -> None:
    statement = sql.SQL("update public.business_profiles set {} = %s where id = %s").format(
        sql.Identifier(column)
    )
    with as_role(conn, "authenticated", world.owner), pytest.raises(pg_errors.CheckViolation):
        conn.execute(statement, (items, world.owner.profile_id))


@pytest.mark.parametrize("column", ["sales_channels", "product_categories"])
def test_valid_profile_list_items_are_accepted(
    conn: psycopg.Connection, world: World, column: str
) -> None:
    items = ["x" * 80, "Café & bakery 🍰", " padded ", "Online"]
    statement = sql.SQL("update public.business_profiles set {} = %s where id = %s").format(
        sql.Identifier(column)
    )
    with as_role(conn, "authenticated", world.owner):
        assert conn.execute(statement, (items, world.owner.profile_id)).rowcount == 1
    with as_role(conn, "authenticated", world.owner):  # an empty list is fine too
        assert conn.execute(statement, ([], world.owner.profile_id)).rowcount == 1


def test_new_profile_with_invalid_items_is_rejected(conn: psycopg.Connection, world: World) -> None:
    with as_role(conn, "authenticated", world.no_profile), pytest.raises(pg_errors.CheckViolation):
        conn.execute(
            "insert into public.business_profiles (user_id, business_name, product_categories)"
            " values (%s, 'My shop', %s)",
            (world.no_profile.user_id, ["Shoes", ""]),
        )


# ----- TD-005: child rows share their parent's owner (API-written, checked as the API role) -----


def test_owner_matching_foreign_keys_reject_another_users_parent(
    conn: psycopg.Connection, world: World
) -> None:
    owner, stranger = world.owner, world.stranger
    attempts = [
        (
            "insert into public.messages (conversation_id, user_id, role, content)"
            " values (%s, %s, 'user', 'hi')",
            (owner.conversation_id, stranger.user_id),
        ),
        (
            "insert into public.analysis_runs (conversation_id, user_id, dataset_version_id,"
            " tool_name, status) values (%s, %s, %s, 'kpi_summary', 'success')",
            (owner.conversation_id, stranger.user_id, stranger.version_id),
        ),
        (
            # Both required columns set (migration 010), so only the run's owner key fails.
            "insert into public.saved_insights (user_id, analysis_run_id, title, answer_json,"
            " dataset_id) values (%s, %s, 'x', '{}', %s)",
            (stranger.user_id, owner.run_id, stranger.dataset_id),
        ),
        (
            "insert into public.answer_feedback (analysis_run_id, user_id, rating)"
            " values (%s, %s, 1)",
            (owner.run_id, stranger.user_id),
        ),
        # The stranger's own conversation, but the owner's run.
        (
            "insert into public.messages (conversation_id, user_id, role, content, analysis_run_id)"
            " values (%s, %s, 'assistant', 'x', %s)",
            (stranger.conversation_id, stranger.user_id, owner.run_id),
        ),
        (
            "insert into public.datasets (user_id, business_profile_id, name, original_filename,"
            " file_type) values (%s, %s, 'x', 'x.csv', 'csv')",
            (stranger.user_id, owner.profile_id),
        ),
        (
            "update public.datasets set business_profile_id = %s where id = %s",
            (owner.profile_id, stranger.dataset_id),
        ),
    ]
    for statement, params in attempts:
        with savepoint(conn), pytest.raises(pg_errors.ForeignKeyViolation):
            conn.execute(statement, params)


# ----- TD-010: version links stay within one dataset -----


def test_current_version_must_belong_to_the_dataset(conn: psycopg.Connection, world: World) -> None:
    with savepoint(conn), pytest.raises(pg_errors.ForeignKeyViolation):
        conn.execute(
            "update public.datasets set current_version_id = %s where id = %s",
            (world.stranger.version_id, world.owner.dataset_id),
        )


def test_parent_version_must_belong_to_the_same_dataset(
    conn: psycopg.Connection, world: World
) -> None:
    insert = (
        "insert into public.dataset_versions (dataset_id, version_no, parent_version_id, kind)"
        " values (%s, 2, %s, 'prepared')"
    )
    with savepoint(conn), pytest.raises(pg_errors.ForeignKeyViolation):
        conn.execute(insert, (world.owner.dataset_id, world.stranger.version_id))
    with savepoint(conn):  # a parent in the same dataset is fine
        conn.execute(insert, (world.owner.dataset_id, world.owner.version_id))


def test_deleting_a_version_clears_only_the_links(conn: psycopg.Connection, world: World) -> None:
    child_id = uuid.uuid4()
    conn.execute(
        "insert into public.dataset_versions (id, dataset_id, version_no, parent_version_id,"
        " kind) values (%s, %s, 2, %s, 'prepared')",
        (child_id, world.owner.dataset_id, world.owner.version_id),
    )
    conn.execute("delete from public.dataset_versions where id = %s", (world.owner.version_id,))
    child = conn.execute(
        "select dataset_id, parent_version_id from public.dataset_versions where id = %s",
        (child_id,),
    ).fetchone()
    dataset = conn.execute(
        "select current_version_id from public.datasets where id = %s", (world.owner.dataset_id,)
    ).fetchone()
    assert child == (world.owner.dataset_id, None)
    assert dataset == (None,)


# ----- TD-016: idempotency and duplicate insights -----


def test_client_message_id_only_on_user_messages(conn: psycopg.Connection, world: World) -> None:
    insert = (
        "insert into public.messages (conversation_id, user_id, role, content, client_message_id)"
        " values (%s, %s, %s, 'text', %s)"
    )
    owner = world.owner
    with savepoint(conn), pytest.raises(pg_errors.CheckViolation):
        conn.execute(insert, (owner.conversation_id, owner.user_id, "assistant", uuid.uuid4()))
    with savepoint(conn):
        conn.execute(insert, (owner.conversation_id, owner.user_id, "assistant", None))
        conn.execute(insert, (owner.conversation_id, owner.user_id, "user", uuid.uuid4()))


def test_repeated_client_message_id_is_rejected(conn: psycopg.Connection, world: World) -> None:
    insert = (
        "insert into public.messages (conversation_id, user_id, role, content, client_message_id)"
        " values (%s, %s, 'user', 'What were sales?', %s)"
    )
    owner, client_message_id = world.owner, uuid.uuid4()
    conn.execute(insert, (owner.conversation_id, owner.user_id, client_message_id))
    with savepoint(conn), pytest.raises(pg_errors.UniqueViolation):
        conn.execute(insert, (owner.conversation_id, owner.user_id, client_message_id))


def test_one_saved_insight_per_run(conn: psycopg.Connection, world: World) -> None:
    with savepoint(conn), pytest.raises(pg_errors.UniqueViolation):
        conn.execute(
            "insert into public.saved_insights (user_id, analysis_run_id, title, answer_json,"
            " dataset_id) values (%s, %s, 'Sales again', '{}', %s)",
            (world.owner.user_id, world.owner.run_id, world.owner.dataset_id),
        )


# ----- TD-004: the shared demo cannot be deleted -----


def test_demo_dataset_cannot_be_deleted(conn: psycopg.Connection, world: World) -> None:
    with savepoint(conn), pytest.raises(pg_errors.RaiseException, match="demo datasets"):
        conn.execute("delete from public.datasets where id = %s", (world.demo.dataset_id,))


def test_ready_demo_version_cannot_be_deleted(conn: psycopg.Connection, world: World) -> None:
    with savepoint(conn), pytest.raises(pg_errors.RaiseException, match="demo dataset versions"):
        conn.execute("delete from public.dataset_versions where id = %s", (world.demo.version_id,))


def test_demo_account_cannot_be_deleted(conn: psycopg.Connection, world: World) -> None:
    # The cascade reaches the profile and the dataset; whichever guard fires first (005's delete
    # guard, or 011's read-only guard on the profile) refuses with P0001 and a demo message.
    with savepoint(conn), pytest.raises(pg_errors.RaiseException, match="demo") as caught:
        conn.execute("delete from auth.users where id = %s", (world.demo.user_id,))
    assert caught.value.sqlstate == "P0001"
    still_there = conn.execute(
        "select (select count(*) from auth.users where id = %s),"
        " (select count(*) from public.datasets where id = %s),"
        " (select count(*) from public.business_profiles where id = %s)",
        (world.demo.user_id, world.demo.dataset_id, world.demo.profile_id),
    ).fetchone()
    assert still_there == (1, 1, 1)


def add_demo_version(
    conn: psycopg.Connection, world: World, version_no: int, status: str
) -> uuid.UUID:
    version_id = uuid.uuid4()
    conn.execute(
        "insert into public.dataset_versions (id, dataset_id, version_no, kind, status)"
        " values (%s, %s, %s, 'original', %s)",
        (version_id, world.demo.dataset_id, version_no, status),
    )
    return version_id


@pytest.mark.parametrize("status", ["processing", "failed"])
def test_demo_version_that_never_became_ready_can_be_deleted(
    conn: psycopg.Connection, world: World, status: str
) -> None:
    # 005 allows it; with 011 any change to the demo also needs the maintenance hatch.
    with demo_maintenance(conn):
        version_id = add_demo_version(conn, world, 2, status)
        deleted = conn.execute(
            "delete from public.dataset_versions where id = %s", (version_id,)
        ).rowcount
    assert deleted == 1


def test_unready_demo_version_in_use_cannot_be_deleted(
    conn: psycopg.Connection, world: World
) -> None:
    # The hatch stays open for the deletes too, so the refusal comes from 005's rule (which no
    # maintenance setting relaxes), not from 011.
    with demo_maintenance(conn):
        used_by_run = add_demo_version(conn, world, 2, "failed")
        conn.execute(
            "insert into public.analysis_runs (user_id, dataset_version_id, tool_name, status)"
            " values (%s, %s, 'kpi_summary', 'failed')",
            (world.guest.user_id, used_by_run),
        )
        current = add_demo_version(conn, world, 3, "processing")
        conn.execute(
            "update public.datasets set current_version_id = %s where id = %s",
            (current, world.demo.dataset_id),
        )
        for version_id in (used_by_run, current):
            with (
                savepoint(conn),
                pytest.raises(pg_errors.RaiseException, match="demo dataset versions"),
            ):
                conn.execute("delete from public.dataset_versions where id = %s", (version_id,))


def test_users_own_datasets_and_versions_can_be_deleted(
    conn: psycopg.Connection, world: World
) -> None:
    deleted = conn.execute(
        "delete from public.datasets where id = %s", (world.owner.dataset_id,)
    ).rowcount
    assert deleted == 1
    left = conn.execute(
        "select count(*) from public.dataset_versions where id = %s", (world.owner.version_id,)
    ).fetchone()
    assert left == (0,)


def test_non_demo_version_delete_passes_the_demo_trigger(
    conn: psycopg.Connection, world: World
) -> None:
    # Migration 005: the trigger on dataset_versions no longer reads a datasets-only field.
    version_id = world.stranger.version_id
    assert version_id is not None
    deleted = conn.execute(
        "delete from public.dataset_versions where id = %s", (version_id,)
    ).rowcount
    assert deleted == 1
    assert ids_visible(conn, "dataset_versions", {version_id}) == set()
    assert world.stranger.column_id is not None
    assert ids_visible(conn, "dataset_columns", {world.stranger.column_id}) == set()


def assert_user_data_gone(conn: psycopg.Connection, user: Account) -> None:
    for table, row_id in dataset_ids(user).items():
        assert ids_visible(conn, table, {row_id}) == set(), table
    for table in USER_HISTORY_TABLES:
        assert ids_visible(conn, table, user.history_ids(table)) == set(), table
    usage = conn.execute(
        "select count(*) from public.usage_counters where user_id = %s", (user.user_id,)
    ).fetchone()
    assert usage == (0,)


@pytest.mark.parametrize("anonymous", [False, True], ids=["registered", "guest"])
def test_deleting_a_user_with_a_non_demo_dataset_succeeds(
    conn: psycopg.Connection, anonymous: bool
) -> None:
    # Migration 005: the delete cascades into datasets and versions through the demo trigger.
    user = seed_account(conn, anonymous=anonymous)
    deleted = conn.execute("delete from auth.users where id = %s", (user.user_id,)).rowcount
    assert deleted == 1
    assert_user_data_gone(conn, user)


def test_deleting_a_guest_with_demo_history_keeps_the_demo(
    conn: psycopg.Connection, world: World
) -> None:
    # The 48-hour purge path: a guest's runs on the demo version go, the demo stays.
    guest_id = new_user(conn, anonymous=True)
    conversation_id, run_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "insert into public.conversations (id, user_id, dataset_id) values (%s, %s, %s)",
        (conversation_id, guest_id, world.demo.dataset_id),
    )
    conn.execute(
        "insert into public.analysis_runs (id, conversation_id, user_id, dataset_version_id,"
        " tool_name, status) values (%s, %s, %s, %s, 'kpi_summary', 'success')",
        (run_id, conversation_id, guest_id, world.demo.version_id),
    )
    conn.execute(
        "insert into public.answer_feedback (analysis_run_id, user_id, rating) values (%s, %s, 1)",
        (run_id, guest_id),
    )
    deleted = conn.execute("delete from auth.users where id = %s", (guest_id,)).rowcount
    assert deleted == 1
    assert ids_visible(conn, "conversations", {conversation_id}) == set()
    assert ids_visible(conn, "analysis_runs", {run_id}) == set()
    for table, row_id in dataset_ids(world.demo).items():
        assert ids_visible(conn, table, {row_id}) == {row_id}, table


def test_demo_delete_function_stays_hardened(conn: psycopg.Connection) -> None:
    row = conn.execute(
        "select p.prosecdef, p.proconfig,"
        " has_function_privilege('anon', p.oid, 'execute'),"
        " has_function_privilege('authenticated', p.oid, 'execute')"
        " from pg_catalog.pg_proc p where p.oid = 'public.prevent_demo_delete()'::regprocedure"
    ).fetchone()
    assert row is not None
    security_definer, config, anon_can_execute, authenticated_can_execute = row
    assert security_definer is False
    assert config is not None and any(c.startswith("search_path=") for c in config)
    assert (anon_can_execute, authenticated_can_execute) == (False, False)


# ----- migration 007 (TD-047): detached runs and insights -----


@pytest.mark.parametrize("name", ["detach_conversation_runs", "detach_version_runs"])
def test_detach_functions_stay_hardened(conn: psycopg.Connection, name: str) -> None:
    row = conn.execute(
        "select p.prosecdef, p.proconfig,"
        " has_function_privilege('anon', p.oid, 'execute'),"
        " has_function_privilege('authenticated', p.oid, 'execute')"
        " from pg_catalog.pg_proc p where p.oid = to_regprocedure(%s)",
        (f"public.{name}()",),
    ).fetchone()
    assert row is not None
    security_definer, config, anon_can_execute, authenticated_can_execute = row
    assert security_definer is False
    assert config is not None and any(c.startswith("search_path=") for c in config)
    assert (anon_can_execute, authenticated_can_execute) == (False, False)


def test_detached_runs_and_insights_stay_private(conn: psycopg.Connection, world: World) -> None:
    owner = world.owner
    conn.execute("delete from public.conversations where id = %s", (owner.conversation_id,))
    run = conn.execute(
        "select conversation_id from public.analysis_runs where id = %s", (owner.run_id,)
    ).fetchone()
    insight = conn.execute(
        "select analysis_run_id from public.saved_insights where id = %s", (owner.insight_id,)
    ).fetchone()
    assert run == (None,)
    assert insight == (None,)  # the insight keeps its copy; its run link is cleared
    for account, anonymous in ((world.stranger, False), (world.guest, True)):
        with as_role(conn, "authenticated", account, anonymous=anonymous):
            assert ids_visible(conn, "analysis_runs", owner.history_ids("analysis_runs")) == set()
            assert ids_visible(conn, "saved_insights", owner.history_ids("saved_insights")) == set()
    with as_role(conn, "authenticated", owner):
        assert ids_visible(conn, "analysis_runs", owner.history_ids("analysis_runs")) == {
            owner.run_id
        }
        assert ids_visible(conn, "saved_insights", owner.history_ids("saved_insights")) == {
            owner.insight_id
        }
    with as_role(conn, "anon"):
        assert ids_visible(conn, "analysis_runs", owner.history_ids("analysis_runs")) == set()


def test_deleting_a_version_keeps_its_run_without_the_link(
    conn: psycopg.Connection, world: World
) -> None:
    conn.execute("delete from public.dataset_versions where id = %s", (world.owner.version_id,))
    row = conn.execute(
        "select dataset_version_id, parameters_json, result_json, chart_spec_json"
        " from public.analysis_runs where id = %s",
        (world.owner.run_id,),
    ).fetchone()
    assert row == (None, {}, None, None)
    links = conn.execute(
        "select (select analysis_run_id from public.saved_insights where id = %s),"
        " (select count(*) from public.answer_feedback where id = %s)",
        (world.owner.insight_id, world.owner.feedback_id),
    ).fetchone()
    assert links == (None, 0)
    # The stranger's run on their own version is untouched.
    theirs = conn.execute(
        "select dataset_version_id from public.analysis_runs where id = %s",
        (world.stranger.run_id,),
    ).fetchone()
    assert theirs == (world.stranger.version_id,)
