"""The shared demo dataset (PRD 9.2): only scripts/seed_demo.py uses these functions; no API
route imports them.

The demo account is a registered user that the seed script marks in app_metadata (users
cannot edit it). Every function that reads or writes the account's rows takes its user_id;
set_demo_flag is the only code in the backend that sets datasets.is_demo, and only on the
account's own dataset whose current version is the one the caller just made.

Migration 011 (TD-100) makes the demo's rows read-only in the database: a change to them passes
only inside demo_maintenance(), which opens the hatch for the current transaction alone.
Without 011 the setting has no effect.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

DEMO_MARK = "retailinsight_demo"  # app_metadata key set when the seed script creates the account

_ACCOUNT_SQL = (
    "select id, is_anonymous, coalesce((raw_app_meta_data ->> %s)::boolean, false),"
    " coalesce(banned_until > now(), false)"
    " from auth.users where lower(email) = lower(%s)"
)
_ALL_DEMO_SQL = "select id, user_id from public.datasets where is_demo order by created_at, id"
_DATASETS_SQL = (
    "select d.id, d.name, d.original_filename, d.is_demo, d.status, v.id, v.version_no,"
    " v.kind, v.status, v.row_count, v.parquet_path, v.prep_steps_json,"
    " (select count(*) from public.dataset_versions a where a.dataset_id = d.id)"
    " from public.datasets d"
    " left join public.dataset_versions v on v.id = d.current_version_id and v.dataset_id = d.id"
    " where d.user_id = %s order by d.created_at, d.id"
)
_OTHER_ROWS_SQL = (
    "select (select count(*) from public.conversations where user_id = %s),"
    " (select count(*) from public.analysis_runs where user_id = %s),"
    " (select count(*) from public.saved_insights where user_id = %s)"
)
_UPSERT_PROFILE_SQL = (
    "insert into public.business_profiles"
    " (user_id, business_name, business_type, industry, sales_channels, country, region,"
    " currency, locale, timezone, product_categories)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " on conflict (user_id) do update set business_name = excluded.business_name,"
    " business_type = excluded.business_type, industry = excluded.industry,"
    " sales_channels = excluded.sales_channels, country = excluded.country,"
    " region = excluded.region, currency = excluded.currency, locale = excluded.locale,"
    " timezone = excluded.timezone, product_categories = excluded.product_categories,"
    " updated_at = now()"
)
# One seed at a time per database; released when the transaction ends (pooler-safe).
_LOCK_SEED_SQL = "select pg_advisory_xact_lock(hashtext('retailinsight.seed_demo'))"
_SET_DEMO_SQL = (
    "update public.datasets set is_demo = true, name = %s, updated_at = now()"
    " where id = %s and user_id = %s and current_version_id = %s and status = 'ready'"
    " and not is_demo returning id"
)
# Migration 011's hatch: the value is this transaction's own id, so it never matches in another
# transaction, even where a pooled server connection keeps a setting.
_MAINTENANCE_ON_SQL = (
    "select set_config('retailinsight.demo_maintenance', pg_current_xact_id()::text, true)"
)
_MAINTENANCE_OFF_SQL = "select set_config('retailinsight.demo_maintenance', '', true)"


@dataclass(frozen=True)
class DemoAccount:
    user_id: UUID
    is_anonymous: bool
    marked: bool  # app_metadata carries DEMO_MARK = true
    banned: bool = False  # banned in Supabase Auth now (banned_until in the future)


@dataclass(frozen=True)
class AccountDataset:
    """One of the account's datasets with its current version (None fields: no version)."""

    dataset_id: UUID
    name: str
    original_filename: str
    is_demo: bool
    status: str
    version_id: UUID | None
    version_no: int | None
    version_kind: str | None
    version_status: str | None
    row_count: int | None
    parquet_path: str | None
    prep_steps: list[dict[str, Any]] | None
    version_count: int  # every version of the dataset, current or not


@dataclass(frozen=True)
class OtherRows:
    conversations: int
    runs: int
    insights: int

    @property
    def empty(self) -> bool:
        return self.conversations == self.runs == self.insights == 0


@dataclass(frozen=True)
class DemoProfile:
    business_name: str
    business_type: str
    industry: str
    sales_channels: list[str]
    country: str
    region: str
    currency: str
    locale: str
    timezone: str
    product_categories: list[str]


def find_account(conn: psycopg.Connection, *, email: str) -> DemoAccount | None:
    """The auth user with this email (case-insensitive), or None. Read-only."""
    row = conn.execute(_ACCOUNT_SQL, (DEMO_MARK, email)).fetchone()
    if row is None:
        return None
    return DemoAccount(
        user_id=row[0], is_anonymous=bool(row[1]), marked=bool(row[2]), banned=bool(row[3])
    )


def demo_datasets(conn: psycopg.Connection) -> list[tuple[UUID, UUID]]:
    """(dataset id, owner id) of every demo dataset in the project. Read-only; ids only."""
    return [(r[0], r[1]) for r in conn.execute(_ALL_DEMO_SQL).fetchall()]


def account_datasets(conn: psycopg.Connection, *, user_id: UUID) -> list[AccountDataset]:
    return [
        AccountDataset(
            dataset_id=r[0],
            name=r[1],
            original_filename=r[2],
            is_demo=bool(r[3]),
            status=r[4],
            version_id=r[5],
            version_no=r[6],
            version_kind=r[7],
            version_status=r[8],
            row_count=r[9],
            parquet_path=r[10],
            prep_steps=r[11] if isinstance(r[11], list) else None,
            version_count=int(r[12]),
        )
        for r in conn.execute(_DATASETS_SQL, (user_id,)).fetchall()
    ]


def other_rows(conn: psycopg.Connection, *, user_id: UUID) -> OtherRows:
    """Counts of the account's own conversations, runs and saved insights (a seeded demo
    account has none: guests' rows on the demo belong to the guests)."""
    row = conn.execute(_OTHER_ROWS_SQL, (user_id, user_id, user_id)).fetchone()
    if row is None:  # pragma: no cover - an aggregate always returns a row
        raise RuntimeError("count query returned no row")
    return OtherRows(conversations=int(row[0]), runs=int(row[1]), insights=int(row[2]))


def upsert_profile(conn: psycopg.Connection, *, user_id: UUID, profile: DemoProfile) -> None:
    conn.execute(
        _UPSERT_PROFILE_SQL,
        (
            user_id,
            profile.business_name,
            profile.business_type,
            profile.industry,
            profile.sales_channels,
            profile.country,
            profile.region,
            profile.currency,
            profile.locale,
            profile.timezone,
            profile.product_categories,
        ),
    )


def lock_seed(conn: psycopg.Connection) -> None:
    conn.execute(_LOCK_SEED_SQL)


@contextmanager
def demo_maintenance(conn: psycopg.Connection) -> Iterator[None]:
    """Let changes to the demo's rows through for the statements in the block (migration 011).

    Closed again when the block ends, also when it raises and the transaction is still usable
    (an error caught inside a savepoint). An aborted transaction is left to its rollback, which
    undoes the local setting; a statement there would only hide the original error."""
    conn.execute(_MAINTENANCE_ON_SQL)
    try:
        yield
    finally:
        if conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS:
            conn.execute(_MAINTENANCE_OFF_SQL)


def set_demo_flag(
    conn: psycopg.Connection, *, user_id: UUID, dataset_id: UUID, version_id: UUID, name: str
) -> bool:
    """Rename the account's own ready dataset and mark it as the demo, only while version_id
    is its current version; False when nothing matched. With migration 011 the caller must be
    inside demo_maintenance()."""
    row = conn.execute(_SET_DEMO_SQL, (name, dataset_id, user_id, version_id)).fetchone()
    return row is not None
