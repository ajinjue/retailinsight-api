"""The demo seed's SQL (app/db/repositories/demo.py and the script's final step) on the
development database.

Every test runs inside one transaction that is always rolled back, as in
tests/test_db_security.py: is_demo = true is never committed, so live users never see a test
dataset and an interrupted test leaves nothing behind. The tests create their own users and
rows and only look at those ids, so they pass whether or not the real demo exists on dev.
The project-wide guards (another account's demo) are tested on fakes in test_seed_demo.py.

Marked db; needs TEST_DATABASE_URL (the owner runs `uv run --env-file .env pytest -q -m db`).
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys
import uuid
from collections.abc import Iterator
from types import ModuleType

import psycopg
import pytest
from psycopg import errors as pg_errors

from app.db.repositories import demo as demo_repo
from app.db.repositories.business_profiles import get_business_settings
from app.db.repositories.datasets import (
    NewDataset,
    NewPreparedVersion,
    create_dataset_with_version,
    delete_dataset,
    get_owned_dataset,
    list_columns,
)
from app.frames import LoadedDataset
from app.frames.loader import read_parquet_frame
from app.ingestion.pipeline import prepare_upload
from app.preparation.service import build_output
from tests.conftest import make_settings

pytestmark = pytest.mark.db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
ROOT = pathlib.Path(__file__).resolve().parent.parent
SAMPLE_ROWS = 300  # enough for every Enrich step; keeps each test quick
SETTINGS = make_settings()
_PARQUET: dict[uuid.UUID, bytes] = {}  # version 1 files by dataset id (no Storage here)


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("seed_demo_db", ROOT / "scripts" / "seed_demo.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["seed_demo_db"] = module
    spec.loader.exec_module(module)
    return module


seed_demo = _load_script()


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    connection = psycopg.connect(
        TEST_DATABASE_URL, prepare_threshold=None, connect_timeout=5, autocommit=False
    )
    try:
        connection.execute("select set_config('statement_timeout', '20000', true)")
        yield connection
    finally:
        connection.rollback()  # nothing a test creates is ever committed
        connection.close()


def new_user(
    conn: psycopg.Connection, *, marked: bool | None = True, anonymous: bool = False
) -> tuple[uuid.UUID, str]:
    user_id = uuid.uuid4()
    email = f"seed-test-{user_id.hex}@Example.com"
    meta = {} if marked is None else {demo_repo.DEMO_MARK: marked}
    conn.execute(
        "insert into auth.users (id, email, is_anonymous, raw_app_meta_data)"
        " values (%s, %s, %s, %s::jsonb)",
        (user_id, email, anonymous, json.dumps(meta)),
    )
    return user_id, email


def version_1(conn: psycopg.Connection, user_id: uuid.UUID) -> uuid.UUID:
    """The profile and version 1 as an upload writes them (rows only; no Storage)."""
    demo_repo.upsert_profile(conn, user_id=user_id, profile=seed_demo.PROFILE)
    lines = seed_demo.CSV_PATH.read_text(encoding="utf-8").splitlines()[: SAMPLE_ROWS + 1]
    prepared = prepare_upload(seed_demo.UPLOAD_NAME, ("\n".join(lines) + "\n").encode(), SETTINGS)
    dataset_id = uuid.uuid4()
    create_dataset_with_version(
        conn,
        user_id=user_id,
        new=NewDataset(
            dataset_id=dataset_id,
            version_id=uuid.uuid4(),
            name=prepared.name,
            original_filename=prepared.original_filename,
            file_type=prepared.kind.file_type,
            original_path=f"datasets/{user_id}/{dataset_id}/original.csv",
            parquet_path=f"datasets/{user_id}/{dataset_id}/v1.parquet",
            file_size_bytes=len(prepared.data),
            profile=prepared.profiled.profile,
        ),
    )
    _PARQUET[dataset_id] = prepared.parquet
    return dataset_id


def final_step(conn: psycopg.Connection, user_id: uuid.UUID, dataset_id: uuid.UUID) -> uuid.UUID:
    """Version 2 in memory, then the script's final step in this (rolled-back) transaction."""
    version = get_owned_dataset(conn, user_id=user_id, dataset_id=dataset_id)
    assert version is not None
    loaded = LoadedDataset(
        version=version,
        columns=list_columns(conn, user_id=user_id, version=version),
        frame=read_parquet_frame(_PARQUET[dataset_id]),
        business=get_business_settings(conn, user_id=user_id, dataset_id=dataset_id),
    )
    loaded, updates = seed_demo._confirmed(loaded)
    out, _ = build_output(SETTINGS, loaded, seed_demo.STEPS)
    version_id = uuid.uuid4()
    new = NewPreparedVersion(
        version_id=version_id,
        base=loaded.version,
        parquet_path=f"datasets/{user_id}/{dataset_id}/versions/{version_id}.parquet",
        file_size_bytes=len(out.parquet),
        profile=out.profiled.profile,
        prep_steps=out.prep_steps,
        derived=out.derived,
        roles=out.roles,
    )
    created = seed_demo._final_step(user_id, dataset_id, updates)(conn, new)
    assert created is not None and created.version_no == 2
    return version_id


# ----- the account -----


def test_find_account_reads_the_mark_and_the_guest_flag(conn: psycopg.Connection) -> None:
    marked, marked_email = new_user(conn)
    _, unmarked_email = new_user(conn, marked=None)
    _, false_email = new_user(conn, marked=False)
    guest, guest_email = new_user(conn, anonymous=True)
    found = demo_repo.find_account(conn, email=marked_email.lower())
    assert found == demo_repo.DemoAccount(marked, False, True, banned=False)
    assert demo_repo.find_account(conn, email=unmarked_email).marked is False  # type: ignore[union-attr]
    assert demo_repo.find_account(conn, email=false_email).marked is False  # type: ignore[union-attr]
    assert demo_repo.find_account(conn, email=guest_email) == demo_repo.DemoAccount(
        guest, True, True
    )
    assert demo_repo.find_account(conn, email=f"nobody-{uuid.uuid4().hex}@example.com") is None


def test_find_account_reads_the_ban(conn: psycopg.Connection) -> None:
    banned, banned_email = new_user(conn)
    lapsed, lapsed_email = new_user(conn)
    conn.execute(
        "update auth.users set banned_until = now() + interval '876000 hours' where id = %s",
        (banned,),
    )
    conn.execute(
        "update auth.users set banned_until = now() - interval '1 hour' where id = %s", (lapsed,)
    )
    assert demo_repo.find_account(conn, email=banned_email).banned is True  # type: ignore[union-attr]
    assert demo_repo.find_account(conn, email=lapsed_email).banned is False  # type: ignore[union-attr]


def test_the_profile_is_written_once_per_account_and_updated(conn: psycopg.Connection) -> None:
    user_id, _ = new_user(conn)
    demo_repo.upsert_profile(conn, user_id=user_id, profile=seed_demo.PROFILE)
    conn.execute(
        "update public.business_profiles set region = 'Quebec' where user_id = %s", (user_id,)
    )
    demo_repo.upsert_profile(conn, user_id=user_id, profile=seed_demo.PROFILE)
    rows = conn.execute(
        "select business_name, country, region, currency, locale, timezone"
        " from public.business_profiles where user_id = %s",
        (user_id,),
    ).fetchall()
    assert rows == [("Demo Retail Co.", "Canada", "Ontario", "CAD", "en-CA", "America/Toronto")]


# ----- the final step -----


def test_the_final_step_makes_the_demo_in_one_transaction(conn: psycopg.Connection) -> None:
    user_id, _ = new_user(conn)
    dataset_id = version_1(conn, user_id)
    (before,) = demo_repo.account_datasets(conn, user_id=user_id)
    assert (before.name, before.original_filename, before.is_demo, before.version_no) == (
        "demo_retail_clean",
        "demo_retail_clean.csv",
        False,
        1,
    )
    assert (before.version_kind, before.version_count) == ("original", 1)
    version_id = final_step(conn, user_id, dataset_id)
    (after,) = demo_repo.account_datasets(conn, user_id=user_id)
    assert after.is_demo and after.name == "Demo Retail Co."
    assert after.version_count == 2
    assert (after.version_id, after.version_no, after.version_kind) == (version_id, 2, "prepared")
    assert after.row_count == SAMPLE_ROWS
    assert {s["step"]["operation"] for s in after.prep_steps or []} == seed_demo.OPERATIONS
    assert (dataset_id, user_id) in demo_repo.demo_datasets(conn)
    version = conn.execute(
        "select id from public.dataset_versions where id = %s", (version_id,)
    ).fetchone()
    assert version is not None
    roles = dict(
        conn.execute(
            "select column_name, confirmed_role from public.dataset_columns"
            " where dataset_version_id = %s",
            (version_id,),
        ).fetchall()
    )
    assert set(roles) == seed_demo.EXPECTED_COLUMNS
    assert all(roles[name] == role for name, (role, _) in seed_demo.COLUMNS.items())
    assert demo_repo.other_rows(conn, user_id=user_id).empty


def test_the_flag_is_set_only_on_the_accounts_own_current_version(
    conn: psycopg.Connection,
) -> None:
    user_id, _ = new_user(conn)
    stranger, _ = new_user(conn)
    dataset_id = version_1(conn, user_id)
    (d,) = demo_repo.account_datasets(conn, user_id=user_id)
    assert d.version_id is not None
    flag = demo_repo.set_demo_flag
    assert not flag(
        conn, user_id=stranger, dataset_id=dataset_id, version_id=d.version_id, name="x"
    )
    assert not flag(conn, user_id=user_id, dataset_id=dataset_id, version_id=uuid.uuid4(), name="x")
    with demo_repo.demo_maintenance(conn):  # migration 011: flagging is a change to a demo row
        assert flag(conn, user_id=user_id, dataset_id=dataset_id, version_id=d.version_id, name="x")
    assert not flag(conn, user_id=user_id, dataset_id=dataset_id, version_id=d.version_id, name="y")


def test_a_second_final_step_stops_when_the_account_already_has_its_demo(
    conn: psycopg.Connection,
) -> None:
    user_id, _ = new_user(conn)
    # Both version 1s first: once the first is the demo, the account's profile is the demo's,
    # and a second profile write would need the maintenance hatch (migration 011).
    first, second = version_1(conn, user_id), version_1(conn, user_id)
    final_step(conn, user_id, first)
    conn.execute("savepoint second_run")
    with pytest.raises(seed_demo.SeedError, match="appeared while this run"):
        final_step(conn, user_id, second)
    conn.execute("rollback to savepoint second_run")


def test_another_accounts_demo_does_not_block_this_accounts_final_step(
    conn: psycopg.Connection,
) -> None:
    other, _ = new_user(conn)
    final_step(conn, other, version_1(conn, other))  # stands in for the real demo on dev
    user_id, _ = new_user(conn)
    final_step(conn, user_id, version_1(conn, user_id))


def test_a_leftover_can_be_deleted_but_the_finished_demo_cannot(conn: psycopg.Connection) -> None:
    user_id, _ = new_user(conn)
    leftover = version_1(conn, user_id)
    assert delete_dataset(conn, user_id=user_id, dataset_id=leftover) is not None
    demo = version_1(conn, user_id)
    final_step(conn, user_id, demo)
    assert delete_dataset(conn, user_id=user_id, dataset_id=demo) is None  # not is_demo filter
    conn.execute("savepoint raw_delete")
    with pytest.raises(pg_errors.RaiseException, match="demo datasets cannot be deleted"):
        conn.execute("delete from public.datasets where id = %s", (demo,))
    conn.execute("rollback to savepoint raw_delete")


def test_the_hatch_closes_after_an_error_caught_in_a_savepoint(conn: psycopg.Connection) -> None:
    """Security review of 011, L2: a caught error inside the block must not leave the
    maintenance hatch open for the rest of the transaction (works with or without 011)."""
    setting = "select current_setting('retailinsight.demo_maintenance', true)"
    with pytest.raises(pg_errors.DivisionByZero), demo_repo.demo_maintenance(conn):
        xid = conn.execute("select pg_current_xact_id()::text").fetchone()
        assert conn.execute(setting).fetchone() == xid  # control: open inside the block
        with conn.transaction():  # a savepoint
            conn.execute("select 1 / 0")
    assert conn.execute(setting).fetchone() == ("",)


def test_the_seed_lock_can_be_taken_in_a_transaction(conn: psycopg.Connection) -> None:
    demo_repo.lock_seed(conn)
    demo_repo.lock_seed(conn)  # re-entrant within the same transaction
