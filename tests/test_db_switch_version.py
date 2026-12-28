"""switch_current_version against the development database (marker db, TD-077).

Covers the SQL behind tests/test_switch_version_api.py: ownership and the demo, a version of
another dataset or one that is not ready, the stale check (409), the version that is already
current (nothing written), no upload counted, preparing again from an earlier version, and
the row lock shared with prepare apply, in both directions. Everything runs in rolled-back
transactions, except the two lock tests, which commit their own user's rows and delete them
with the user.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any

import psycopg
import pytest

from app.db import Database
from app.db.repositories.datasets import (
    VersionChangedError,
    create_prepared_version,
    get_readable_dataset,
    list_columns,
    next_version_no,
    switch_current_version,
    update_columns,
)
from app.schemas.datasets import ColumnUpdate
from tests.conftest import make_settings
from tests.test_db_datasets import TEST_DATABASE_URL, flag_demo, new_user, register, savepoint
from tests.test_db_datasets import conn as conn  # noqa: F401 - fixture
from tests.test_db_prepare import _wait_until_blocked_on_a_lock, new_version, owned

pytestmark = pytest.mark.db

LOCK_QUERY = "%select current_version_id from public.datasets%"


def two_versions(conn: psycopg.Connection, owner: uuid.UUID) -> tuple[uuid.UUID, Any, Any]:
    """(dataset id, version 1 id, version 2 id) with version 2 current."""
    v1 = register(conn, owner)
    v2 = new_version(owner, owned(conn, owner, v1.dataset_id))
    assert create_prepared_version(conn, user_id=owner, new=v2) is not None
    return v1.dataset_id, v1.version_id, v2.version_id


def dataset_row(conn: psycopg.Connection, dataset_id: uuid.UUID) -> Any:
    """The row's physical id changes with every update, even inside one transaction."""
    return conn.execute(
        "select ctid::text, current_version_id, updated_at from public.datasets where id = %s",
        (dataset_id,),
    ).fetchone()


def switch(
    conn: psycopg.Connection, user: uuid.UUID, dataset_id: uuid.UUID, target: Any, expected: Any
) -> Any:
    return switch_current_version(
        conn, user_id=user, dataset_id=dataset_id, version_id=target, expected_version_id=expected
    )


def test_switching_back_and_preparing_again(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    dataset_id, v1, v2 = two_versions(conn, owner)
    on_v2 = owned(conn, owner, dataset_id)
    update_columns(
        conn,
        user_id=owner,
        version=on_v2,
        updates=[ColumnUpdate(column_name="category", confirmed_role="category")],
    )
    ref = switch(conn, owner, dataset_id, v1, v2)
    assert ref is not None and (ref.version_id, ref.version_no) == (v1, 1)
    current = get_readable_dataset(conn, user_id=owner, dataset_id=dataset_id)
    assert current is not None and current.version_id == v1
    roles = {
        c.column_name: c.confirmed_role for c in list_columns(conn, user_id=owner, version=ref)
    }
    assert roles["category"] is None  # version 2's role is not copied back
    assert next_version_no(conn, user_id=owner, version=ref) == 3
    v3 = new_version(owner, owned(conn, owner, dataset_id))
    created = create_prepared_version(conn, user_id=owner, new=v3)
    assert created is not None and created.version_no == 3
    parent = conn.execute(
        "select parent_version_id from public.dataset_versions where id = %s", (v3.version_id,)
    ).fetchone()
    assert parent == (v1,)
    assert {c.column_name: c.confirmed_role for c in created.columns}["category"] is None
    # Version 2 is still there with its own role.
    v2_roles = conn.execute(
        "select confirmed_role from public.dataset_columns"
        " where dataset_version_id = %s and column_name = 'category'",
        (v2,),
    ).fetchone()
    assert v2_roles == ("category",)


def test_only_a_ready_version_of_the_users_own_non_demo_dataset(conn: psycopg.Connection) -> None:
    owner, stranger = new_user(conn), new_user(conn)
    dataset_id, v1, v2 = two_versions(conn, owner)
    mine_other = register(conn, owner)
    theirs = register(conn, stranger)
    pending = uuid.uuid4()
    conn.execute(
        "insert into public.dataset_versions (id, dataset_id, version_no, kind, status)"
        " values (%s, %s, 9, 'prepared', 'processing')",
        (pending, dataset_id),
    )
    before = dataset_row(conn, dataset_id)
    for target in (mine_other.version_id, theirs.version_id, uuid.uuid4(), pending):
        assert switch(conn, owner, dataset_id, target, v2) is None
    assert switch(conn, stranger, dataset_id, v1, v2) is None  # not the stranger's dataset
    assert switch(conn, owner, uuid.uuid4(), v1, v2) is None
    assert dataset_row(conn, dataset_id) == before
    demo_id, d1, d2 = two_versions(conn, owner)
    flag_demo(conn, demo_id)
    demo_before = dataset_row(conn, demo_id)
    assert switch(conn, owner, demo_id, d1, d2) is None  # never the demo, not even its owner
    assert dataset_row(conn, demo_id) == demo_before


def test_a_stale_expected_version_raises_and_writes_nothing(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    dataset_id, v1, _v2 = two_versions(conn, owner)
    before = dataset_row(conn, dataset_id)
    with savepoint(conn), pytest.raises(VersionChangedError):
        switch(conn, owner, dataset_id, v1, uuid.uuid4())
    assert dataset_row(conn, dataset_id) == before


def test_the_current_version_is_not_written_again(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    dataset_id, v1, v2 = two_versions(conn, owner)
    before = dataset_row(conn, dataset_id)
    for expected in (v2, v1, uuid.uuid4()):  # a stale expected version too
        ref = switch(conn, owner, dataset_id, v2, expected)
        assert ref is not None and ref.version_id == v2
    assert dataset_row(conn, dataset_id) == before  # same tuple: no update ran


def test_a_switch_counts_no_upload(conn: psycopg.Connection) -> None:
    owner = new_user(conn)
    dataset_id, v1, v2 = two_versions(conn, owner)
    usage = (
        "select count(*), coalesce(sum(uploads), 0) from public.usage_counters where user_id = %s"
    )
    before = conn.execute(usage, (owner,)).fetchone()
    assert switch(conn, owner, dataset_id, v1, v2) is not None
    assert conn.execute(usage, (owner,)).fetchone() == before
    versions = conn.execute(
        "select count(*) from public.dataset_versions where dataset_id = %s", (dataset_id,)
    ).fetchone()
    assert versions == (2,)  # nothing copied


# ----- the row lock shared with prepare apply (committed data, removed with the user) -----


def _committed_two_versions(database: Database, owner: uuid.UUID) -> tuple[uuid.UUID, Any, Any]:
    with database.connection() as setup:
        setup.execute("insert into auth.users (id) values (%s)", (owner,))
        return two_versions(setup, owner)


def test_a_switch_waits_for_an_apply_and_then_is_409() -> None:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    database = Database(make_settings(database_url=TEST_DATABASE_URL))
    owner = uuid.uuid4()
    try:
        dataset_id, v1, v2 = _committed_two_versions(database, owner)
        outcome: list[Any] = []
        apply_holds_lock = threading.Event()

        def switch_meanwhile() -> None:
            apply_holds_lock.wait(timeout=10)
            try:
                with database.connection() as other:
                    outcome.append(switch(other, owner, dataset_id, v1, v2))
            except VersionChangedError as exc:
                outcome.append(exc)

        thread = threading.Thread(target=switch_meanwhile)
        thread.start()
        with database.connection() as first:
            v3 = new_version(owner, owned(first, owner, dataset_id))
            assert create_prepared_version(first, user_id=owner, new=v3) is not None
            apply_holds_lock.set()
            _wait_until_blocked_on_a_lock(database, thread, LOCK_QUERY)
        thread.join(timeout=20)
        assert len(outcome) == 1 and isinstance(outcome[0], VersionChangedError)
        with database.connection() as check:
            assert dataset_row(check, dataset_id)[1] == v3.version_id  # the apply won
    finally:
        with database.connection() as cleanup:
            cleanup.execute("delete from auth.users where id = %s", (owner,))
        database.close()


def test_an_apply_waits_for_a_switch_and_then_is_refused() -> None:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    database = Database(make_settings(database_url=TEST_DATABASE_URL))
    owner = uuid.uuid4()
    try:
        dataset_id, v1, v2 = _committed_two_versions(database, owner)
        with database.connection() as setup:
            base = owned(setup, owner, dataset_id)  # version 2, as a preview saw it
        outcome: list[Any] = []
        switch_holds_lock = threading.Event()

        def apply_meanwhile() -> None:
            switch_holds_lock.wait(timeout=10)
            try:
                with database.connection() as other:
                    outcome.append(
                        create_prepared_version(other, user_id=owner, new=new_version(owner, base))
                    )
            except VersionChangedError as exc:
                outcome.append(exc)

        thread = threading.Thread(target=apply_meanwhile)
        thread.start()
        with database.connection() as first:
            assert switch(first, owner, dataset_id, v1, v2) is not None
            switch_holds_lock.set()
            _wait_until_blocked_on_a_lock(database, thread, LOCK_QUERY)
        thread.join(timeout=20)
        assert len(outcome) == 1 and isinstance(outcome[0], VersionChangedError)
        with database.connection() as check:
            assert dataset_row(check, dataset_id)[1] == v1  # the switch won
            versions = check.execute(
                "select count(*) from public.dataset_versions where dataset_id = %s",
                (dataset_id,),
            ).fetchone()
            assert versions == (2,)
    finally:
        with database.connection() as cleanup:
            cleanup.execute("delete from auth.users where id = %s", (owner,))
        database.close()
