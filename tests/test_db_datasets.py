"""app/db/repositories/datasets.py and app/usage against the development database (marker db).

Every test runs in one transaction that is always rolled back: the users, datasets and files
paths it creates are never committed. Covers the SQL behind the fast tests' FakeDatasetDb:
ownership and demo filters, the one-transaction registration, column updates, delete and
TD-020's purged-user mapping, and TD-009's access checks for versions, conversations and
analysis runs.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import errors as pg_errors
from psycopg import sql

from app.db import Database
from app.db.repositories.analysis_runs import NewAnalysisRun, insert_analysis_run
from app.db.repositories.business_profiles import (
    DEFAULT_BUSINESS_SETTINGS,
    BusinessSettings,
    get_business_settings,
)
from app.db.repositories.conversations import create_conversation
from app.db.repositories.datasets import (
    NewDataset,
    UnknownColumnError,
    create_dataset_with_version,
    delete_dataset,
    get_owned_dataset,
    get_readable_dataset,
    get_readable_version,
    list_columns,
    update_columns,
)
from app.db.repositories.demo import demo_maintenance
from app.db.repositories.usage import get_usage_for_day
from app.errors import UnauthorizedError
from app.ingestion.csv_reader import read_csv
from app.profiling import profile_table
from app.schemas.datasets import ColumnUpdate, DatasetProfile
from app.usage import refund_upload, reserve_upload, utc_today
from tests.conftest import make_settings

pytestmark = pytest.mark.db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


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
def savepoint(conn: psycopg.Connection) -> Iterator[None]:
    conn.execute("savepoint step")
    try:
        yield
    finally:
        conn.execute("rollback to savepoint step")
        conn.execute("release savepoint step")


def new_user(conn: psycopg.Connection, *, anonymous: bool = False) -> uuid.UUID:
    user_id = uuid.uuid4()
    conn.execute("insert into auth.users (id, is_anonymous) values (%s, %s)", (user_id, anonymous))
    return user_id


def flag_demo(conn: psycopg.Connection, dataset_id: uuid.UUID) -> None:
    """Flag a test dataset as the demo (never committed: the test's transaction is rolled back).

    With migration 011 flagging is a change to a demo row, so it runs with the maintenance hatch
    open; the hatch is closed again at once, so the rest of the test runs as the API would.
    Without 011 the hatch has no effect."""
    with demo_maintenance(conn):
        conn.execute("update public.datasets set is_demo = true where id = %s", (dataset_id,))


def make_demo(conn: psycopg.Connection, new: NewDataset) -> None:
    flag_demo(conn, new.dataset_id)


def run_for(version_id: uuid.UUID, conversation_id: uuid.UUID | None = None) -> NewAnalysisRun:
    return NewAnalysisRun(
        version_id=version_id,
        tool_name="aggregate_metric",
        parameters={"metric": {"column": "sales_amount", "agg": "sum"}},
        status="success",
        result={"data": {"value": 10.5}},
        chart_spec={"type": "kpi"},
        tool_ms=3,
        conversation_id=conversation_id,
    )


def small_profile() -> DatasetProfile:
    data = (
        b"order_id,order_date,sales_amount,category\n"
        b"A1,2025-06-01,10.50,Home\nA2,2025-06-02,,Toys\n"
    )
    return profile_table(read_csv(data, make_settings())).profile


def register(
    conn: psycopg.Connection, user_id: uuid.UUID, profile: DatasetProfile | None = None
) -> NewDataset:
    dataset_id = uuid.uuid4()
    new = NewDataset(
        dataset_id=dataset_id,
        version_id=uuid.uuid4(),
        name="sales",
        original_filename="sales.csv",
        file_type="csv",
        original_path=f"datasets/{user_id}/{dataset_id}/original.csv",
        parquet_path=f"datasets/{user_id}/{dataset_id}/v1.parquet",
        file_size_bytes=123,
        profile=profile or small_profile(),
    )
    create_dataset_with_version(conn, user_id=user_id, new=new)
    return new


def test_registration_writes_ready_rows_and_links_the_profile(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    profile_id = uuid.uuid4()
    conn.execute(
        "insert into public.business_profiles (id, user_id, business_name) values (%s, %s, 'S')",
        (profile_id, owner),
    )
    new = register(conn, owner)
    row = conn.execute(
        "select d.status, d.is_demo, d.business_profile_id, d.current_version_id, v.status,"
        " v.version_no, v.kind, v.row_count, v.profile_json->>'row_count'"
        " from public.datasets d join public.dataset_versions v on v.dataset_id = d.id"
        " where d.id = %s",
        (new.dataset_id,),
    ).fetchone()
    assert row == ("ready", False, profile_id, new.version_id, "ready", 1, "original", 2, "2")
    names = conn.execute(
        "select column_name, source_name, suggested_role from public.dataset_columns"
        " where dataset_version_id = %s order by position",
        (new.version_id,),
    ).fetchall()
    assert [n[0] for n in names] == ["order_id", "order_date", "sales_amount", "category"]
    assert names[2][2] == "revenue"


def test_failed_registration_leaves_nothing() -> None:
    """Through Database.connection(): a failure mid-registration commits nothing."""
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    database = Database(make_settings(database_url=TEST_DATABASE_URL))
    owner = uuid.uuid4()
    profile = small_profile()
    # The same column name twice: the unique constraint fails after the dataset row is written.
    duplicate = profile.model_copy(update={"columns": [profile.columns[0], profile.columns[0]]})
    try:
        with database.connection() as setup:
            setup.execute("insert into auth.users (id) values (%s)", (owner,))
        with pytest.raises(pg_errors.UniqueViolation), database.connection() as failing:
            register(failing, owner, duplicate)
        with database.connection() as check:
            count = check.execute(
                "select count(*) from public.datasets where user_id = %s", (owner,)
            ).fetchone()
        assert count == (0,)
    finally:
        with database.connection() as cleanup:
            cleanup.execute("delete from auth.users where id = %s", (owner,))
        database.close()


def test_reads_allow_the_owner_and_the_demo_only(conn: psycopg.Connection) -> None:
    owner, stranger = new_user(conn), new_user(conn)
    own = register(conn, owner)
    demo = register(conn, stranger)
    make_demo(conn, demo)

    mine = get_readable_dataset(conn, user_id=owner, dataset_id=own.dataset_id)
    assert mine is not None and mine.version_id == own.version_id
    assert get_readable_dataset(conn, user_id=stranger, dataset_id=own.dataset_id) is None
    assert get_readable_dataset(conn, user_id=owner, dataset_id=demo.dataset_id) is not None
    assert get_readable_dataset(conn, user_id=owner, dataset_id=uuid.uuid4()) is None
    assert len(list_columns(conn, user_id=owner, version=mine)) == 4
    assert list_columns(conn, user_id=stranger, version=mine) == []

    assert get_owned_dataset(conn, user_id=owner, dataset_id=own.dataset_id) is not None
    assert get_owned_dataset(conn, user_id=stranger, dataset_id=own.dataset_id) is None
    # Not even the demo owner may change the demo.
    assert get_owned_dataset(conn, user_id=stranger, dataset_id=demo.dataset_id) is None


def test_column_updates_are_owner_only(conn: psycopg.Connection) -> None:
    owner, stranger = new_user(conn), new_user(conn)
    new = register(conn, owner)
    version = get_owned_dataset(conn, user_id=owner, dataset_id=new.dataset_id)
    assert version is not None
    update_columns(
        conn,
        user_id=owner,
        version=version,
        updates=[ColumnUpdate(column_name="category", confirmed_role="category", unit="n/a")],
    )
    update_columns(
        conn,
        user_id=owner,
        version=version,
        updates=[ColumnUpdate(column_name="category", description="Product group")],
    )
    columns = {c.column_name: c for c in list_columns(conn, user_id=owner, version=version)}
    assert columns["category"].confirmed_role == "category"
    assert columns["category"].unit == "n/a"  # not sent the second time: unchanged
    assert columns["category"].description == "Product group"

    with pytest.raises(UnknownColumnError):
        update_columns(
            conn,
            user_id=stranger,
            version=version,
            updates=[ColumnUpdate(column_name="category", confirmed_role="other")],
        )
    with pytest.raises(UnknownColumnError):
        update_columns(
            conn,
            user_id=owner,
            version=version,
            updates=[ColumnUpdate(column_name="missing", confirmed_role="other")],
        )


def test_invalid_role_is_refused_by_the_schema_too(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    new = register(conn, owner)
    with savepoint(conn), pytest.raises(pg_errors.CheckViolation):
        conn.execute(
            "update public.dataset_columns set confirmed_role = 'boss'"
            " where dataset_version_id = %s",
            (new.version_id,),
        )


def test_delete_is_owner_only_and_never_the_demo(conn: psycopg.Connection) -> None:
    owner, stranger = new_user(conn), new_user(conn)
    own = register(conn, owner)
    demo = register(conn, owner)
    make_demo(conn, demo)

    assert delete_dataset(conn, user_id=stranger, dataset_id=own.dataset_id) is None
    assert delete_dataset(conn, user_id=owner, dataset_id=demo.dataset_id) is None
    paths = delete_dataset(conn, user_id=owner, dataset_id=own.dataset_id)
    assert sorted(paths or []) == sorted([own.original_path, own.parquet_path])
    left = conn.execute(
        "select count(*) from public.dataset_versions where dataset_id = %s", (own.dataset_id,)
    ).fetchone()
    assert left == (0,)
    still = conn.execute(
        "select is_demo from public.datasets where id = %s", (demo.dataset_id,)
    ).fetchone()
    assert still == (True,)


def test_purged_user_upload_count_is_unauthorized(conn: psycopg.Connection) -> None:
    with savepoint(conn), pytest.raises(UnauthorizedError):
        # no such auth.users row
        reserve_upload(conn, user_id=uuid.uuid4(), day=utc_today(), limit=10)


# ----- TD-022: an upload is counted only below the limit, and given back after a failure -----


def test_reserve_upload_stops_at_the_limit(conn: psycopg.Connection) -> None:
    user, day = new_user(conn), utc_today()
    first = reserve_upload(conn, user_id=user, day=day, limit=2)  # inserts the day's row
    second = reserve_upload(conn, user_id=user, day=day, limit=2)
    assert first is not None and (first.questions, first.uploads) == (0, 1)
    assert second is not None and second.uploads == 2
    assert reserve_upload(conn, user_id=user, day=day, limit=2) is None
    assert get_usage_for_day(conn, user_id=user, usage_date=day).uploads == 2


def test_reserve_upload_on_the_first_upload_of_the_day_with_limit_1(
    conn: psycopg.Connection,
) -> None:
    user, day = new_user(conn), utc_today()
    assert reserve_upload(conn, user_id=user, day=day, limit=1) is not None
    assert reserve_upload(conn, user_id=user, day=day, limit=1) is None
    assert get_usage_for_day(conn, user_id=user, usage_date=day).uploads == 1


def test_a_zero_limit_inserts_nothing(conn: psycopg.Connection) -> None:
    user, day = new_user(conn), utc_today()
    assert reserve_upload(conn, user_id=user, day=day, limit=0) is None
    row = conn.execute(
        "select count(*) from public.usage_counters where user_id = %s", (user,)
    ).fetchone()
    assert row == (0,)


def test_an_upload_refund_never_goes_below_zero_and_keeps_questions(
    conn: psycopg.Connection,
) -> None:
    from app.usage import record_question

    user, day = new_user(conn), utc_today()
    assert not refund_upload(conn, user_id=user, day=day)  # no row
    record_question(conn, user_id=user, day=day)
    assert reserve_upload(conn, user_id=user, day=day, limit=10) is not None
    assert refund_upload(conn, user_id=user, day=day)
    assert not refund_upload(conn, user_id=user, day=day)
    counts = get_usage_for_day(conn, user_id=user, usage_date=day)
    assert (counts.questions, counts.uploads) == (1, 0)


# ----- TD-009: versions, conversations and runs -----


def test_readable_version_allows_the_owner_and_the_demo_only(conn: psycopg.Connection) -> None:
    owner, stranger = new_user(conn), new_user(conn)
    own = register(conn, owner)
    demo = register(conn, stranger)
    make_demo(conn, demo)

    mine = get_readable_version(conn, user_id=owner, version_id=own.version_id)
    assert mine is not None and mine.dataset_id == own.dataset_id
    assert get_readable_version(conn, user_id=stranger, version_id=own.version_id) is None
    assert get_readable_version(conn, user_id=owner, version_id=demo.version_id) is not None
    assert get_readable_version(conn, user_id=owner, version_id=uuid.uuid4()) is None


def test_conversation_needs_a_readable_dataset(conn: psycopg.Connection) -> None:
    owner, stranger = new_user(conn), new_user(conn)
    own = register(conn, owner)
    assert (
        create_conversation(conn, user_id=owner, dataset_id=own.dataset_id, is_guest=False)
        is not None
    )
    assert (
        create_conversation(conn, user_id=stranger, dataset_id=own.dataset_id, is_guest=False)
        is None
    )
    assert create_conversation(conn, user_id=owner, dataset_id=uuid.uuid4(), is_guest=False) is None


def test_user_bs_version_in_user_as_conversation_is_refused(conn: psycopg.Connection) -> None:
    user_a, user_b = new_user(conn), new_user(conn)
    dataset_a, dataset_b = register(conn, user_a), register(conn, user_b)
    conversation = create_conversation(
        conn, user_id=user_a, dataset_id=dataset_a.dataset_id, is_guest=False
    )
    assert conversation is not None

    # A cannot point their conversation at B's version...
    assert (
        insert_analysis_run(conn, user_id=user_a, run=run_for(dataset_b.version_id, conversation))
        is None
    )
    # ...and B cannot add a run to A's conversation, not even with B's own version.
    assert (
        insert_analysis_run(conn, user_id=user_b, run=run_for(dataset_b.version_id, conversation))
        is None
    )
    # A's own version of another dataset does not belong to the conversation's dataset.
    other_a = register(conn, user_a)
    assert (
        insert_analysis_run(conn, user_id=user_a, run=run_for(other_a.version_id, conversation))
        is None
    )
    # The matching version is accepted.
    assert (
        insert_analysis_run(conn, user_id=user_a, run=run_for(dataset_a.version_id, conversation))
        is not None
    )
    count = conn.execute(
        "select count(*) from public.analysis_runs where conversation_id = %s", (conversation,)
    ).fetchone()
    assert count == (1,)


def test_demo_version_in_a_guest_conversation_works(conn: psycopg.Connection) -> None:
    demo_owner, guest = new_user(conn), new_user(conn, anonymous=True)
    demo = register(conn, demo_owner)
    make_demo(conn, demo)
    conversation = create_conversation(
        conn, user_id=guest, dataset_id=demo.dataset_id, is_guest=True
    )
    assert conversation is not None
    run_id = insert_analysis_run(conn, user_id=guest, run=run_for(demo.version_id, conversation))
    assert run_id is not None
    row = conn.execute(
        "select user_id, conversation_id, dataset_version_id, status, tool_ms, result_json"
        " from public.analysis_runs where id = %s",
        (run_id,),
    ).fetchone()
    assert row == (guest, conversation, demo.version_id, "success", 3, {"data": {"value": 10.5}})


def test_null_conversation_run_for_another_users_version_is_refused(
    conn: psycopg.Connection,
) -> None:
    owner, stranger = new_user(conn), new_user(conn)
    own = register(conn, owner)
    assert insert_analysis_run(conn, user_id=stranger, run=run_for(own.version_id)) is None
    assert insert_analysis_run(conn, user_id=stranger, run=run_for(uuid.uuid4())) is None
    run_id = insert_analysis_run(conn, user_id=owner, run=run_for(own.version_id))
    assert run_id is not None
    failed = NewAnalysisRun(
        version_id=own.version_id, tool_name="aggregate_metric", parameters={}, status="failed"
    )
    assert insert_analysis_run(conn, user_id=owner, run=failed) is not None


def test_business_settings_come_from_the_dataset_owners_profile(conn: psycopg.Connection) -> None:
    owner, visitor, stranger = new_user(conn), new_user(conn), new_user(conn)
    own = register(conn, owner)
    assert get_business_settings(conn, user_id=owner, dataset_id=own.dataset_id) == (
        DEFAULT_BUSINESS_SETTINGS
    )
    conn.execute(
        "insert into public.business_profiles (user_id, business_name, locale, currency, timezone)"
        " values (%s, 'S', 'fr-CA', 'EUR', 'Europe/Paris')",
        (owner,),
    )
    expected = BusinessSettings(time_zone="Europe/Paris", locale="fr-CA", currency="EUR")
    assert get_business_settings(conn, user_id=owner, dataset_id=own.dataset_id) == expected
    # Another user's dataset reveals nothing: the defaults apply.
    assert get_business_settings(conn, user_id=stranger, dataset_id=own.dataset_id) == (
        DEFAULT_BUSINESS_SETTINGS
    )
    # A demo dataset uses its owner's profile for every visitor.
    make_demo(conn, own)
    assert get_business_settings(conn, user_id=visitor, dataset_id=own.dataset_id) == expected
    # Country and region come with them (feat/enrich-calendar), from the owner's profile only.
    # The profile is now the demo's (found by owner, not by business_profile_id, which is null
    # here): with migration 011 changing it needs the maintenance hatch.
    with demo_maintenance(conn):
        conn.execute(
            "update public.business_profiles set country = 'Canada', region = 'Ontario'"
            " where user_id = %s",
            (owner,),
        )
    placed = BusinessSettings(
        time_zone="Europe/Paris", locale="fr-CA", currency="EUR", country="Canada", region="Ontario"
    )
    assert get_business_settings(conn, user_id=owner, dataset_id=own.dataset_id) == placed
    assert get_business_settings(conn, user_id=visitor, dataset_id=own.dataset_id) == placed


# ----- migration 007 (TD-047): what a dataset, demo version or user delete leaves behind -----

_RUN_COLUMNS = (
    "select conversation_id, dataset_version_id, parameters_json, result_json, chart_spec_json,"
    " tool_name, status, tool_ms, created_at from public.analysis_runs where id = %s"
)


def _history(conn: psycopg.Connection, user_id: uuid.UUID, new: NewDataset) -> dict[str, uuid.UUID]:
    """A conversation run, an /api/analyze run (no conversation), an insight and a rating."""
    cid = create_conversation(conn, user_id=user_id, dataset_id=new.dataset_id, is_guest=False)
    assert cid is not None
    asked = insert_analysis_run(conn, user_id=user_id, run=run_for(new.version_id, cid))
    analyzed = insert_analysis_run(conn, user_id=user_id, run=run_for(new.version_id))
    assert asked is not None and analyzed is not None
    insight = conn.execute(
        "insert into public.saved_insights (user_id, analysis_run_id, title, answer_json,"
        " dataset_id) values (%s, %s, 'Saved', '{\"v\": 1}', %s) returning id",
        (user_id, asked, new.dataset_id),
    ).fetchone()
    assert insight is not None
    conn.execute(
        "insert into public.answer_feedback (analysis_run_id, user_id, rating) values (%s, %s, 1)",
        (asked, user_id),
    )
    return {"cid": cid, "asked": asked, "analyzed": analyzed, "insight": insight[0]}


def _one(conn: psycopg.Connection, sql: str, *args: object) -> tuple[object, ...]:
    row = conn.execute(sql, args).fetchone()
    assert row is not None
    return tuple(row)


# A dataset delete cascades to dataset_versions and to conversations in one statement, in the
# name order of the foreign keys' delete action triggers on datasets (RI_ConstraintTrigger_a_<oid>).
# Re-adding a foreign key (rolled back with the test) gives its trigger a newer oid, so it runs
# last. Migration 008: the detach triggers must work whichever cascade runs first.
_CASCADE_FKS = {
    "versions": ("dataset_versions", "dataset_versions_dataset_id_fkey"),
    "conversations": ("conversations", "conversations_dataset_id_fkey"),
}


def _cascade_order(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "select c.conname from pg_trigger t join pg_constraint c on c.oid = t.tgconstraint"
        " where t.tgrelid = 'public.datasets'::regclass and t.tgtype & 8 = 8"
        " and c.conname = any(%s) order by t.tgname",
        ([name for _, name in _CASCADE_FKS.values()],),
    ).fetchall()
    by_name = {name: key for key, (_, name) in _CASCADE_FKS.items()}
    return [by_name[r[0]] for r in rows]


def _run_last(conn: psycopg.Connection, key: str) -> None:
    table, name = _CASCADE_FKS[key]
    row = conn.execute(
        "select pg_get_constraintdef(oid) from pg_constraint where conname = %s"
        " and conrelid = %s::regclass",
        (name, f"public.{table}"),
    ).fetchone()
    assert row is not None
    target = sql.Identifier("public", table)
    # Short lock wait on the shared dev database; "not valid" skips the table scan (rolled back).
    conn.execute("set local lock_timeout = '5s'")
    conn.execute(sql.SQL("alter table {} drop constraint {}").format(target, sql.Identifier(name)))
    conn.execute(
        sql.SQL("alter table {} add constraint {} {}").format(
            target, sql.Identifier(name), sql.SQL(row[0] + " not valid")
        )
    )


@pytest.mark.parametrize(
    "first",
    [None, "versions", "conversations"],
    ids=["as_installed", "versions_first", "conversations_first"],
)
def test_a_dataset_delete_removes_its_insights_and_keeps_cleared_runs(
    conn: psycopg.Connection, first: str | None
) -> None:
    if first is not None:
        _run_last(conn, "conversations" if first == "versions" else "versions")
        if _cascade_order(conn)[0] != first:
            pytest.skip("trigger oids crossed a digit boundary; name order not controllable")
    owner = new_user(conn)
    gone, kept = register(conn, owner), register(conn, owner)
    g, k = _history(conn, owner, gone), _history(conn, owner, kept)
    before = {r: _one(conn, _RUN_COLUMNS, r) for r in (g["asked"], g["analyzed"])}
    kept_runs = {r: _one(conn, _RUN_COLUMNS, r) for r in (k["asked"], k["analyzed"])}
    # Migration 010: an insight without dataset_id can no longer exist (NOT NULL), so every
    # insight of the deleted dataset goes with it (tests/test_db_insights.py checks the refusal).

    assert delete_dataset(conn, user_id=owner, dataset_id=gone.dataset_id) is not None

    for run_id, old in before.items():
        conv, version, params, result, chart, *telemetry = _one(conn, _RUN_COLUMNS, run_id)
        assert (conv, version, params, result, chart) == (None, None, {}, None, None)
        assert tuple(telemetry) == old[5:]  # tool, status, tool_ms, created_at kept
    assert _one(conn, "select count(*) from public.saved_insights where id = %s", g["insight"]) == (
        0,
    )
    assert _one(
        conn, "select count(*) from public.answer_feedback where analysis_run_id = %s", g["asked"]
    ) == (0,)
    # The other dataset's history is untouched.
    assert {r: _one(conn, _RUN_COLUMNS, r) for r in kept_runs} == kept_runs
    assert _one(
        conn, "select analysis_run_id from public.saved_insights where id = %s", k["insight"]
    ) == (k["asked"],)
    assert _one(
        conn, "select count(*) from public.answer_feedback where analysis_run_id = %s", k["asked"]
    ) == (1,)


def test_a_refused_demo_version_delete_changes_no_run(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    demo = register(conn, owner)
    h = _history(conn, owner, demo)
    make_demo(conn, demo)
    before = _one(conn, _RUN_COLUMNS, h["asked"])
    # The demo guard fires first: triggers on one event fire in name order.
    names = [
        r[0]
        for r in conn.execute(
            "select tgname from pg_trigger where tgrelid = 'public.dataset_versions'::regclass"
            " and not tgisinternal order by tgname"
        ).fetchall()
    ]
    assert names.index("trg_dv_no_demo_delete") < names.index("trg_dv_zz_detach_runs")
    with savepoint(conn), pytest.raises(pg_errors.RaiseException):
        conn.execute("delete from public.dataset_versions where id = %s", (demo.version_id,))
    assert _one(conn, _RUN_COLUMNS, h["asked"]) == before
    assert _one(
        conn, "select count(*) from public.answer_feedback where analysis_run_id = %s", h["asked"]
    ) == (1,)


_USER_ROWS = (
    "select (select count(*) from public.datasets where user_id = %(u)s),"
    " (select count(*) from public.conversations where user_id = %(u)s),"
    " (select count(*) from public.analysis_runs where user_id = %(u)s),"
    " (select count(*) from public.messages where user_id = %(u)s),"
    " (select count(*) from public.saved_insights where user_id = %(u)s),"
    " (select count(*) from public.answer_feedback where user_id = %(u)s)"
)


def test_deleting_a_user_removes_everything_of_theirs(conn: psycopg.Connection) -> None:
    """The user-delete cascade runs after the user row is gone, so the detach triggers skip
    those runs and never update rows the same statement deletes."""
    user, other = new_user(conn), new_user(conn)
    own = register(conn, user)
    _history(conn, user, own)
    _history(conn, user, register(conn, user))
    theirs = _history(conn, other, register(conn, other))
    their_run = _one(conn, _RUN_COLUMNS, theirs["asked"])

    # Proof that the detach triggers skip a deleted user's runs: any clearing of a run's text
    # inside this transaction raises (the temporary trigger is rolled back with the test).
    guard = f"forbid_clear_{uuid.uuid4().hex}"
    conn.execute(
        sql.SQL(
            "create function public.{f}() returns trigger language plpgsql as $$"
            " begin raise exception 'a deleted user''s run was cleared'; end $$"
        ).format(f=sql.Identifier(guard))
    )
    conn.execute(
        sql.SQL(
            "create trigger {t} before update on public.analysis_runs for each row"
            " when (old.parameters_json is distinct from new.parameters_json"
            " or old.result_json is distinct from new.result_json)"
            " execute function public.{f}()"
        ).format(t=sql.Identifier(guard), f=sql.Identifier(guard))
    )

    conn.execute("delete from auth.users where id = %s", (user,))

    row = conn.execute(_USER_ROWS, {"u": user}).fetchone()
    assert row == (0, 0, 0, 0, 0, 0)
    assert _one(conn, _RUN_COLUMNS, theirs["asked"]) == their_run


def test_a_version_delete_touches_only_that_versions_runs(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    new = register(conn, owner)
    second = uuid.uuid4()
    conn.execute(
        "insert into public.dataset_versions (id, dataset_id, version_no, parent_version_id,"
        " kind) values (%s, %s, 2, %s, 'prepared')",
        (second, new.dataset_id, new.version_id),
    )
    first_run = insert_analysis_run(conn, user_id=owner, run=run_for(new.version_id))
    conn.execute("update public.dataset_versions set status = 'ready' where id = %s", (second,))
    second_run = insert_analysis_run(conn, user_id=owner, run=run_for(second))
    assert first_run is not None and second_run is not None
    kept = _one(conn, _RUN_COLUMNS, second_run)
    # Written in this transaction, so the version delete re-checks every foreign key of the
    # insight it updates (dataset_id included; the dataset still exists).
    insight = _one(
        conn,
        "insert into public.saved_insights (user_id, analysis_run_id, title, answer_json,"
        " dataset_id) values (%s, %s, 'Saved', '{}', %s) returning id",
        owner,
        first_run,
        new.dataset_id,
    )[0]
    conn.execute(
        "insert into public.answer_feedback (analysis_run_id, user_id, rating) values (%s, %s, 1)",
        (first_run, owner),
    )

    conn.execute("delete from public.dataset_versions where id = %s", (new.version_id,))

    assert _one(conn, _RUN_COLUMNS, first_run)[1:5] == (None, {}, None, None)
    assert _one(conn, _RUN_COLUMNS, second_run) == kept
    assert _one(
        conn, "select analysis_run_id from public.saved_insights where id = %s", insight
    ) == (None,)
    assert _one(
        conn, "select count(*) from public.answer_feedback where analysis_run_id = %s", first_run
    ) == (0,)


def test_the_guest_purge_removes_a_guest_with_history(conn: psycopg.Connection) -> None:
    purge = conn.execute("select to_regprocedure('ops.purge_guest_users()')").fetchone()
    if purge is None or purge[0] is None:
        pytest.skip("migration 002 (ops.purge_guest_users) is not applied to this database")
    owner = new_user(conn)
    demo = register(conn, owner)
    make_demo(conn, demo)
    guest = new_user(conn, anonymous=True)
    conn.execute(
        "update auth.users set created_at = now() - interval '3 days' where id = %s", (guest,)
    )
    cid = create_conversation(conn, user_id=guest, dataset_id=demo.dataset_id, is_guest=True)
    assert cid is not None
    run_id = insert_analysis_run(conn, user_id=guest, run=run_for(demo.version_id, cid))
    assert run_id is not None
    conn.execute(
        "insert into public.saved_insights (user_id, analysis_run_id, title, answer_json,"
        " dataset_id) values (%s, %s, 'Guest', '{}', %s)",
        (guest, run_id, demo.dataset_id),
    )
    conn.execute(
        "insert into public.answer_feedback (analysis_run_id, user_id, rating) values (%s, %s, 1)",
        (run_id, guest),
    )

    conn.execute("select ops.purge_guest_users()")

    assert conn.execute(_USER_ROWS, {"u": guest}).fetchone() == (0, 0, 0, 0, 0, 0)
    assert _one(conn, "select is_demo from public.datasets where id = %s", demo.dataset_id) == (
        True,
    )
