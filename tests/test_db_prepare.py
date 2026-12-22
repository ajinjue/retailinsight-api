"""create_prepared_version against the development database (marker db).

Covers the SQL behind the fast tests' FakeDatasetDb for cleaning: the new version and its
columns, the current-version switch, version 1 left exactly as it was, the stale-base and
ownership checks, deletes that include the new file, and two cleanings at once.
"""

from __future__ import annotations

import dataclasses
import threading
import time
import uuid
from typing import Any

import psycopg
import pytest

from app.db import Database
from app.db.repositories.datasets import (
    DatasetVersionRef,
    NewPreparedVersion,
    VersionChangedError,
    create_prepared_version,
    delete_dataset,
    get_owned_dataset,
    get_readable_dataset,
    get_readable_version,
    list_columns,
    update_columns,
)
from app.ingestion.csv_reader import read_csv
from app.profiling import profile_table
from app.schemas.datasets import ColumnUpdate, DatasetProfile
from tests.conftest import make_settings
from tests.test_db_datasets import TEST_DATABASE_URL, make_demo, new_user, register, savepoint
from tests.test_db_datasets import conn as conn  # noqa: F401 - fixture

pytestmark = pytest.mark.db

STEPS = [
    {
        "step": {"operation": "remove_exact_duplicates", "columns": None},
        "effect": {"operation": "remove_exact_duplicates", "rows_removed": 1},
    }
]


def cleaned_profile(sales: str = "10.50") -> DatasetProfile:
    data = f"order_id,order_date,sales_amount,category\nA1,2025-06-01,{sales},Home\n".encode()
    return profile_table(read_csv(data, make_settings())).profile


def owned(conn: psycopg.Connection, user_id: uuid.UUID, dataset_id: uuid.UUID) -> DatasetVersionRef:
    ref = get_owned_dataset(conn, user_id=user_id, dataset_id=dataset_id)
    assert ref is not None
    return ref


def new_version(
    user_id: uuid.UUID, base: DatasetVersionRef, profile: DatasetProfile | None = None
) -> NewPreparedVersion:
    version_id = uuid.uuid4()
    return NewPreparedVersion(
        version_id=version_id,
        base=base,
        parquet_path=f"datasets/{user_id}/{base.dataset_id}/versions/{version_id}.parquet",
        file_size_bytes=456,
        profile=profile or cleaned_profile(),
        prep_steps=STEPS,
    )


def version_row(conn: psycopg.Connection, version_id: uuid.UUID) -> Any:
    return conn.execute(
        "select row_to_json(v)::text from public.dataset_versions v where id = %s", (version_id,)
    ).fetchone()


def columns_of(conn: psycopg.Connection, version_id: uuid.UUID) -> list[Any]:
    return conn.execute(
        "select column_name, inferred_type, confirmed_role, description, unit"
        " from public.dataset_columns where dataset_version_id = %s order by position",
        (version_id,),
    ).fetchall()


def test_a_prepared_version_becomes_current_and_version_1_is_unchanged(
    conn: psycopg.Connection,
) -> None:
    owner = new_user(conn)
    v1 = register(conn, owner)
    base = owned(conn, owner, v1.dataset_id)
    update_columns(
        conn,
        user_id=owner,
        version=base,
        updates=[
            ColumnUpdate(column_name="category", confirmed_role="category", description="Dept"),
            ColumnUpdate(column_name="sales_amount", confirmed_role="revenue", unit="CAD"),
        ],
    )
    v1_row, v1_columns = version_row(conn, v1.version_id), columns_of(conn, v1.version_id)
    new = new_version(owner, base)

    created = create_prepared_version(conn, user_id=owner, new=new)

    assert created is not None and created.version_no == 2
    row = conn.execute(
        "select version_no, kind, parent_version_id, original_path, parquet_path, status,"
        " row_count, prep_steps_json from public.dataset_versions where id = %s",
        (new.version_id,),
    ).fetchone()
    assert row == (2, "prepared", v1.version_id, None, new.parquet_path, "ready", 1, STEPS)
    current = get_readable_dataset(conn, user_id=owner, dataset_id=v1.dataset_id)
    assert current is not None and current.version_id == new.version_id
    carried = {c[0]: c[2:] for c in columns_of(conn, new.version_id)}
    assert carried["category"] == ("category", "Dept", None)
    assert carried["sales_amount"] == ("revenue", None, "CAD")
    assert {c.column_name: c.confirmed_role for c in created.columns}["sales_amount"] == "revenue"
    # Version 1 is exactly as before and still readable (old answers and exports use it).
    assert version_row(conn, v1.version_id) == v1_row
    assert columns_of(conn, v1.version_id) == v1_columns
    assert get_readable_version(conn, user_id=owner, version_id=v1.version_id) is not None


def test_a_role_that_no_longer_fits_is_dropped(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    v1 = register(conn, owner)
    base = owned(conn, owner, v1.dataset_id)
    update_columns(
        conn,
        user_id=owner,
        version=base,
        updates=[ColumnUpdate(column_name="sales_amount", confirmed_role="revenue")],
    )
    created = create_prepared_version(
        conn, user_id=owner, new=new_version(owner, base, cleaned_profile("n/a value"))
    )
    assert created is not None
    sales = next(c for c in created.columns if c.column_name == "sales_amount")
    assert (sales.inferred_type, sales.confirmed_role, sales.needs_confirmation) == (
        "string",
        None,
        True,
    )


def test_a_stale_base_writes_nothing(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    v1 = register(conn, owner)
    base = owned(conn, owner, v1.dataset_id)
    assert create_prepared_version(conn, user_id=owner, new=new_version(owner, base)) is not None
    count = "select count(*) from public.dataset_versions where dataset_id = %s"
    before = conn.execute(count, (v1.dataset_id,)).fetchone()
    with savepoint(conn), pytest.raises(VersionChangedError):
        create_prepared_version(conn, user_id=owner, new=new_version(owner, base))  # base is v1
    assert conn.execute(count, (v1.dataset_id,)).fetchone() == before


def test_only_the_owner_of_a_non_demo_dataset_can_prepare(conn: psycopg.Connection) -> None:
    owner, stranger = new_user(conn), new_user(conn)
    own = register(conn, owner)
    base = owned(conn, owner, own.dataset_id)
    assert create_prepared_version(conn, user_id=stranger, new=new_version(stranger, base)) is None
    conn.execute("update public.datasets set is_demo = true where id = %s", (own.dataset_id,))
    assert create_prepared_version(conn, user_id=owner, new=new_version(owner, base)) is None
    left = conn.execute(
        "select count(*) from public.dataset_versions where dataset_id = %s", (own.dataset_id,)
    ).fetchone()
    assert left == (1,)


def test_deleting_the_dataset_returns_the_prepared_file_too(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    v1 = register(conn, owner)
    new = new_version(owner, owned(conn, owner, v1.dataset_id))
    assert create_prepared_version(conn, user_id=owner, new=new) is not None
    paths = delete_dataset(conn, user_id=owner, dataset_id=v1.dataset_id)
    assert sorted(paths or []) == sorted([v1.original_path, v1.parquet_path, new.parquet_path])


def _wait_until_blocked_on_a_lock(database: Database, thread: threading.Thread, query: str) -> None:
    """Poll pg_stat_activity until the other transaction's query waits on a lock."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        assert thread.is_alive(), "the other transaction finished without waiting"
        with database.connection() as conn:
            row = conn.execute(
                "select count(*) from pg_stat_activity"
                " where wait_event_type = 'Lock' and query like %s",
                (query,),
            ).fetchone()
        if row is not None and row[0] > 0:
            return
        time.sleep(0.05)
    raise AssertionError("the other transaction never waited on the lock")


def test_two_cleanings_at_once_give_one_version_and_one_conflict() -> None:
    """The second transaction waits for the first's dataset lock, then finds the base is no
    longer current. Committed data, removed at the end with the user."""
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    database = Database(make_settings(database_url=TEST_DATABASE_URL))
    owner = uuid.uuid4()
    try:
        with database.connection() as setup:
            setup.execute("insert into auth.users (id) values (%s)", (owner,))
            v1 = register(setup, owner)
            base = owned(setup, owner, v1.dataset_id)
        outcome: list[Any] = []
        first_holds_lock = threading.Event()

        def second() -> None:
            first_holds_lock.wait(timeout=10)
            try:
                with database.connection() as other:
                    outcome.append(
                        create_prepared_version(other, user_id=owner, new=new_version(owner, base))
                    )
            except VersionChangedError as exc:
                outcome.append(exc)

        thread = threading.Thread(target=second)
        thread.start()
        with database.connection() as first:
            created = create_prepared_version(first, user_id=owner, new=new_version(owner, base))
            first_holds_lock.set()
            _wait_until_blocked_on_a_lock(
                database, thread, "%select current_version_id from public.datasets%"
            )
        thread.join(timeout=20)
        assert created is not None and created.version_no == 2
        assert len(outcome) == 1 and isinstance(outcome[0], VersionChangedError)
        with database.connection() as check:
            numbers = check.execute(
                "select version_no from public.dataset_versions where dataset_id = %s"
                " order by version_no",
                (v1.dataset_id,),
            ).fetchall()
        assert numbers == [(1,), (2,)]
    finally:
        with database.connection() as cleanup:
            cleanup.execute("delete from auth.users where id = %s", (owner,))
        database.close()


def test_a_column_edit_waits_for_an_apply_and_then_edits_the_new_version() -> None:
    """Security review L3: PATCH /columns and apply serialise on the dataset row lock, so an
    edit made while a cleaning commits never lands on the old version: after the wait it either
    finds the new current version or finds none (PostgreSQL re-checks the locked row against
    the version it was joined to; the route then answers 404 and the user retries)."""
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    database = Database(make_settings(database_url=TEST_DATABASE_URL))
    owner = uuid.uuid4()
    try:
        with database.connection() as setup:
            setup.execute("insert into auth.users (id) values (%s)", (owner,))
            v1 = register(setup, owner)
            base = owned(setup, owner, v1.dataset_id)
        edited: list[uuid.UUID | None] = []
        apply_holds_lock = threading.Event()

        def edit() -> None:
            apply_holds_lock.wait(timeout=10)
            with database.connection() as other:
                ref = get_owned_dataset(other, user_id=owner, dataset_id=v1.dataset_id)
                if ref is None:
                    edited.append(None)
                    return
                update_columns(
                    other,
                    user_id=owner,
                    version=ref,
                    updates=[ColumnUpdate(column_name="category", description="Edited")],
                )
                edited.append(ref.version_id)

        thread = threading.Thread(target=edit)
        thread.start()
        with database.connection() as first:
            new = new_version(owner, base)
            assert create_prepared_version(first, user_id=owner, new=new) is not None
            apply_holds_lock.set()
            _wait_until_blocked_on_a_lock(database, thread, "%from public.datasets d%")
        thread.join(timeout=20)
        assert edited in ([new.version_id], [None])
        with database.connection() as check:
            rows = check.execute(
                "select dataset_version_id from public.dataset_columns"
                " where description = 'Edited' and dataset_version_id in (%s, %s)",
                (v1.version_id, new.version_id),
            ).fetchall()
        assert rows == ([(new.version_id,)] if edited[0] else [])  # never version 1
    finally:
        with database.connection() as cleanup:
            cleanup.execute("delete from auth.users where id = %s", (owner,))
        database.close()


def test_derived_columns_are_stored_and_read_back_with_their_derivation(
    conn: psycopg.Connection,
) -> None:
    """is_derived, derivation_json (jsonb) and the role attribute round-trip (feat/enrich-calendar);
    a demo visitor reads them, a stranger reads nothing."""
    owner, visitor, stranger = new_user(conn), new_user(conn), new_user(conn)
    v1 = register(conn, owner)
    base = owned(conn, owner, v1.dataset_id)
    derivation = {
        "operation": "add_calendar_features",
        "output": "category",
        "source": "order_date",
        "formula": 'a test formula with \u00e9 and "quotes"',
        "country": "CA",
        "region": None,
        "categories": ["public"],
        "holidays_version": "0.109",
        "hemisphere": "north",
    }
    new = new_version(owner, base)
    new = dataclasses.replace(new, derived={"category": derivation})
    created = create_prepared_version(conn, user_id=owner, new=new)
    assert created is not None
    row = conn.execute(
        "select is_derived, derivation_json, confirmed_role from public.dataset_columns"
        " where dataset_version_id = %s and column_name = 'category'",
        (new.version_id,),
    ).fetchone()
    assert row == (True, derivation, "attribute")
    plain = conn.execute(
        "select is_derived, derivation_json from public.dataset_columns"
        " where dataset_version_id = %s and column_name = 'sales_amount'",
        (new.version_id,),
    ).fetchone()
    assert plain == (False, None)
    current = owned(conn, owner, v1.dataset_id)
    read = {c.column_name: c for c in list_columns(conn, user_id=owner, version=current)}
    assert read["category"].is_derived and read["category"].derivation == derivation
    assert not read["sales_amount"].is_derived and read["sales_amount"].derivation is None
    assert list_columns(conn, user_id=stranger, version=current) == []
    make_demo(conn, v1)
    shown = {c.column_name: c for c in list_columns(conn, user_id=visitor, version=current)}
    assert shown["category"].derivation == derivation
