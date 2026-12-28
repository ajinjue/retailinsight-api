"""Datasets, versions and columns (public.datasets, dataset_versions, dataset_columns).

Reads allow the owner or a demo dataset; writes require the owner and never touch a demo
dataset. A missing dataset and one the user may not use look the same to the caller (None),
so the API answers 404 in both cases. is_demo is never written here.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import InitVar, dataclass, field
from datetime import datetime
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from app.profiling.roles import role_fits_type
from app.schemas.datasets import (
    CONFIRM_BELOW,
    ColumnProfile,
    ColumnRole,
    ColumnUpdate,
    DatasetColumn,
    DatasetProfile,
)

DERIVED_ROLE: ColumnRole = "attribute"  # a derived column's role unless its step sets one

_strict_dumps = partial(json.dumps, allow_nan=False, ensure_ascii=False)

_INSERT_DATASET_SQL = (
    "insert into public.datasets"
    " (id, user_id, business_profile_id, name, original_filename, file_type, status)"
    " values (%s, %s, (select bp.id from public.business_profiles bp where bp.user_id = %s),"
    " %s, %s, %s, 'processing')"
)
_INSERT_VERSION_SQL = (
    "insert into public.dataset_versions"
    " (id, dataset_id, version_no, kind, original_path, parquet_path, row_count, column_count,"
    " file_size_bytes, profile_json, status)"
    " values (%s, %s, 1, 'original', %s, %s, %s, %s, %s, %s, 'processing')"
)
_INSERT_COLUMN_SQL = (
    "insert into public.dataset_columns"
    " (dataset_version_id, position, column_name, source_name, inferred_type, suggested_role,"
    " role_confidence, null_count, distinct_count, sample_values_json)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
_VERSION_READY_SQL = (
    "update public.dataset_versions set status = 'ready' where id = %s and dataset_id = %s"
)
_DATASET_READY_SQL = (
    "update public.datasets set current_version_id = %s, status = 'ready', updated_at = now()"
    " where id = %s and user_id = %s and not is_demo returning created_at"
)
_READABLE_SQL = (
    "select d.id, d.name, d.is_demo, v.id, v.version_no, v.parquet_path, v.row_count,"
    " v.profile_json"
    " from public.datasets d"
    " join public.dataset_versions v on v.id = d.current_version_id and v.dataset_id = d.id"
    " where d.id = %s and (d.user_id = %s or d.is_demo)"
    " and d.status = 'ready' and v.status = 'ready'"
)
_READABLE_VERSION_SQL = (
    "select d.id, d.name, d.is_demo, v.id, v.version_no, v.parquet_path, v.row_count,"
    " v.profile_json"
    " from public.dataset_versions v"
    " join public.datasets d on d.id = v.dataset_id"
    " where v.id = %s and (d.user_id = %s or d.is_demo)"
    " and d.status = 'ready' and v.status = 'ready'"
)
_OWNED_SQL = (
    "select d.id, d.name, d.is_demo, v.id, v.version_no, v.parquet_path, v.row_count,"
    " v.profile_json"
    " from public.datasets d"
    " join public.dataset_versions v on v.id = d.current_version_id and v.dataset_id = d.id"
    " where d.id = %s and d.user_id = %s and not d.is_demo"
    " and d.status = 'ready' and v.status = 'ready'"
    " for update of d"
)
_COLUMNS_SQL = (
    "select c.position, c.column_name, c.source_name, c.inferred_type, c.suggested_role,"
    " c.role_confidence, c.confirmed_role, c.description, c.unit, c.is_derived,"
    " c.derivation_json"
    " from public.dataset_columns c"
    " join public.dataset_versions v on v.id = c.dataset_version_id"
    " join public.datasets d on d.id = v.dataset_id"
    " where c.dataset_version_id = %s and (d.user_id = %s or d.is_demo)"
    " order by c.position"
)
_UPDATE_COLUMN_SQL = (
    "update public.dataset_columns set"
    " confirmed_role = case when %s::boolean then %s::text else confirmed_role end,"
    " description = case when %s::boolean then %s::text else description end,"
    " unit = case when %s::boolean then %s::text else unit end"
    " where dataset_version_id = %s and column_name = %s"
    " and exists (select 1 from public.dataset_versions v"
    " join public.datasets d on d.id = v.dataset_id"
    " where v.id = public.dataset_columns.dataset_version_id"
    " and d.user_id = %s and not d.is_demo)"
    " returning id"
)
_LOCK_OWNED_SQL = (
    "select id from public.datasets where id = %s and user_id = %s and not is_demo for update"
)
_VERSION_PATHS_SQL = (
    "select original_path, parquet_path from public.dataset_versions where dataset_id = %s"
)
_LOCK_CURRENT_SQL = (
    "select current_version_id from public.datasets"
    " where id = %s and user_id = %s and not is_demo and status = 'ready' for update"
)
_NEXT_VERSION_NO_SQL = (
    "select coalesce(max(version_no), 0) + 1 from public.dataset_versions where dataset_id = %s"
)
_INSERT_PREPARED_VERSION_SQL = (
    "insert into public.dataset_versions"
    " (id, dataset_id, version_no, parent_version_id, kind, original_path, parquet_path,"
    " row_count, column_count, file_size_bytes, profile_json, prep_steps_json, status)"
    " values (%s, %s, %s, %s, 'prepared', null, %s, %s, %s, %s, %s, %s, 'processing')"
)
_INSERT_PREPARED_COLUMN_SQL = (
    "insert into public.dataset_columns"
    " (dataset_version_id, position, column_name, source_name, inferred_type, suggested_role,"
    " role_confidence, confirmed_role, description, unit, null_count, distinct_count,"
    " sample_values_json, is_derived, derivation_json)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
_NEXT_OWN_VERSION_NO_SQL = (
    "select max(v.version_no) + 1 from public.dataset_versions v"
    " join public.datasets d on d.id = v.dataset_id"
    " where v.dataset_id = %s and d.user_id = %s and not d.is_demo"
)
_TARGET_VERSION_SQL = (
    "select id from public.dataset_versions where id = %s and dataset_id = %s and status = 'ready'"
)
_SWITCH_CURRENT_SQL = (
    "update public.datasets set current_version_id = %s, updated_at = now()"
    " where id = %s and user_id = %s and not is_demo returning id"
)
_DELETE_DATASET_SQL = (
    "delete from public.datasets where id = %s and user_id = %s and not is_demo returning id"
)


@dataclass(frozen=True)
class NewDataset:
    dataset_id: UUID
    version_id: UUID
    name: str
    original_filename: str
    file_type: str
    original_path: str
    parquet_path: str
    file_size_bytes: int
    profile: DatasetProfile


# Only this module holds the key, so a DatasetVersionRef always comes from a query that checked
# access (TD-009): callers such as preview_dataset trust the ref without re-checking.
_ISSUED = object()


@dataclass(frozen=True)
class DatasetVersionRef:
    """A ready version the user may read; issued only by this module's access-checked reads."""

    dataset_id: UUID
    name: str
    is_demo: bool
    version_id: UUID
    version_no: int
    parquet_path: str | None
    row_count: int | None
    profile_json: dict[str, Any] | None
    issued_by: InitVar[object]

    def __post_init__(self, issued_by: object) -> None:
        if issued_by is not _ISSUED:
            raise TypeError("DatasetVersionRef is issued only by app/db/repositories/datasets.py")


class UnknownColumnError(LookupError):
    """A column update named a column the version does not have."""


class VersionChangedError(LookupError):
    """The dataset's current version is no longer the base the steps were run on."""


@dataclass(frozen=True)
class NewPreparedVersion:
    version_id: UUID
    base: DatasetVersionRef  # the user's own current version the steps ran on
    parquet_path: str
    file_size_bytes: int
    profile: DatasetProfile
    prep_steps: list[dict[str, Any]]  # each step with its effect counts
    # Derived columns of the new version (added by enrichment or carried and re-derived):
    # name -> derivation (stored in derivation_json, with is_derived true).
    derived: dict[str, dict[str, Any]] = field(default_factory=dict)
    # name -> the role its step gives a derived column (DERIVED_ROLE when not given).
    roles: Mapping[str, ColumnRole] = field(default_factory=dict)


@dataclass(frozen=True)
class PreparedVersion:
    version_no: int
    columns: list[DatasetColumn]  # as written in the committed transaction


def create_dataset_with_version(
    conn: psycopg.Connection, *, user_id: UUID, new: NewDataset
) -> datetime:
    """Insert the dataset, version 1 and its columns, then mark them ready; returns created_at.

    Runs in the caller's transaction (one Database.connection() block), so either everything
    is written or nothing is.
    """
    profile = new.profile
    conn.execute(
        _INSERT_DATASET_SQL,
        (new.dataset_id, user_id, user_id, new.name, new.original_filename, new.file_type),
    )
    conn.execute(
        _INSERT_VERSION_SQL,
        (
            new.version_id,
            new.dataset_id,
            new.original_path,
            new.parquet_path,
            profile.row_count,
            profile.column_count,
            new.file_size_bytes,
            Jsonb(profile.model_dump(mode="json"), dumps=_strict_dumps),
        ),
    )
    rows = [
        (
            new.version_id,
            c.position,
            c.name,
            c.source_name,
            c.inferred_type,
            c.suggested_role,
            c.role_confidence,
            c.null_count,
            c.distinct_count,
            Jsonb(c.sample_values, dumps=_strict_dumps),
        )
        for c in profile.columns
    ]
    with conn.cursor() as cursor:
        cursor.executemany(_INSERT_COLUMN_SQL, rows)
    conn.execute(_VERSION_READY_SQL, (new.version_id, new.dataset_id))
    row = conn.execute(_DATASET_READY_SQL, (new.version_id, new.dataset_id, user_id)).fetchone()
    if row is None:  # the row was inserted above in this transaction
        raise RuntimeError("dataset row missing after insert")
    created_at: datetime = row[0]
    return created_at


def _version_ref(row: tuple[Any, ...] | None) -> DatasetVersionRef | None:
    if row is None:
        return None
    return DatasetVersionRef(
        dataset_id=row[0],
        name=row[1],
        is_demo=row[2],
        version_id=row[3],
        version_no=row[4],
        parquet_path=row[5],
        row_count=row[6],
        profile_json=row[7],
        issued_by=_ISSUED,
    )


def get_readable_dataset(
    conn: psycopg.Connection, *, user_id: UUID, dataset_id: UUID
) -> DatasetVersionRef | None:
    """The ready current version of the user's own dataset or of a demo dataset."""
    return _version_ref(conn.execute(_READABLE_SQL, (dataset_id, user_id)).fetchone())


def get_readable_version(
    conn: psycopg.Connection, *, user_id: UUID, version_id: UUID
) -> DatasetVersionRef | None:
    """A ready version (current or not) of the user's own dataset or of a demo dataset."""
    return _version_ref(conn.execute(_READABLE_VERSION_SQL, (version_id, user_id)).fetchone())


def get_owned_dataset(
    conn: psycopg.Connection, *, user_id: UUID, dataset_id: UUID
) -> DatasetVersionRef | None:
    """The user's own (non-demo) dataset, locked for this transaction."""
    return _version_ref(conn.execute(_OWNED_SQL, (dataset_id, user_id)).fetchone())


def _needs_confirmation(confidence: float | None, confirmed_role: str | None) -> bool:
    # A confirmed role settles the column, whatever the suggestion's confidence.
    return confirmed_role is None and (confidence is None or confidence < CONFIRM_BELOW)


def new_dataset_columns(new: NewDataset) -> list[DatasetColumn]:
    """The columns exactly as create_dataset_with_version writes them, without reading back.

    The upload response is built from this after the commit, so a committed upload is never
    reported as failed by a second database round trip (TD-027). role_confidence is rounded
    like the numeric(4,3) column stores it.
    """
    columns = []
    for c in new.profile.columns:
        confidence = round(c.role_confidence, 3)
        columns.append(
            DatasetColumn(
                position=c.position,
                column_name=c.name,
                source_name=c.source_name,
                inferred_type=c.inferred_type,
                suggested_role=c.suggested_role,
                role_confidence=confidence,
                needs_confirmation=_needs_confirmation(confidence, None),
                confirmed_role=None,
                description=None,
                unit=None,
            )
        )
    return columns


def list_columns(
    conn: psycopg.Connection, *, user_id: UUID, version: DatasetVersionRef
) -> list[DatasetColumn]:
    """Columns of a version of the user's own dataset or of a demo dataset."""
    rows = conn.execute(_COLUMNS_SQL, (version.version_id, user_id)).fetchall()
    return [
        DatasetColumn(
            position=r[0],
            column_name=r[1],
            source_name=r[2],
            inferred_type=r[3],
            suggested_role=r[4],
            role_confidence=float(r[5]) if r[5] is not None else None,
            needs_confirmation=_needs_confirmation(float(r[5]) if r[5] is not None else None, r[6]),
            confirmed_role=r[6],
            description=r[7],
            unit=r[8],
            is_derived=bool(r[9]),
            derivation=r[10] if r[9] and isinstance(r[10], dict) else None,
        )
        for r in rows
    ]


def update_columns(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    version: DatasetVersionRef,
    updates: list[ColumnUpdate],
) -> None:
    """Apply the updates to a version of the user's own non-demo dataset.

    Raises UnknownColumnError when a column is not in the version (or the version is not the
    user's); the caller's transaction then rolls back every update of the request.
    """
    for update in updates:
        fields = update.model_fields_set
        row = conn.execute(
            _UPDATE_COLUMN_SQL,
            (
                "confirmed_role" in fields,
                update.confirmed_role,
                "description" in fields,
                update.description,
                "unit" in fields,
                update.unit,
                version.version_id,
                update.column_name,
                user_id,
            ),
        ).fetchone()
        if row is None:
            raise UnknownColumnError(update.column_name)


def delete_dataset(
    conn: psycopg.Connection, *, user_id: UUID, dataset_id: UUID
) -> list[str] | None:
    """Delete the user's own non-demo dataset (versions and columns cascade).

    Migration 007 (TD-047): its conversations, messages, ratings and saved insights go; its
    runs stay as cost records without the version and conversation links or their text.

    Returns the storage keys of every version, or None when there is no such dataset. The
    caller commits the row delete first and removes the files afterwards: a Storage failure
    then leaves only orphaned files, which are logged for clean-up (TD-021), never a ready
    dataset without its files.
    """
    if conn.execute(_LOCK_OWNED_SQL, (dataset_id, user_id)).fetchone() is None:
        return None
    paths = [
        path
        for row in conn.execute(_VERSION_PATHS_SQL, (dataset_id,)).fetchall()
        for path in row
        if path
    ]
    if conn.execute(_DELETE_DATASET_SQL, (dataset_id, user_id)).fetchone() is None:
        return None  # pragma: no cover - locked above in this transaction
    return paths


def _carried_column(
    column: ColumnProfile, previous: DatasetColumn | None
) -> tuple[ColumnRole | None, str | None, str | None]:
    """Confirmed role, description and unit carried forward from the base version's column of
    the same name; a role that no longer fits the column's type is dropped (TD-034)."""
    if previous is None:
        return None, None, None
    role = previous.confirmed_role
    if role is not None and not role_fits_type(role, column.inferred_type):
        role = None
    return role, previous.description, previous.unit


def create_prepared_version(
    conn: psycopg.Connection, *, user_id: UUID, new: NewPreparedVersion
) -> PreparedVersion | None:
    """Insert a prepared version after the base, carry the column memory forward and make it
    the dataset's current version, in the caller's transaction.

    Returns None when the dataset is gone or not the user's own non-demo dataset; raises
    VersionChangedError when its current version is no longer the base. The base's columns
    are read under the dataset lock, so a role confirmed while the steps ran is kept.
    """
    base = new.base
    row = conn.execute(_LOCK_CURRENT_SQL, (base.dataset_id, user_id)).fetchone()
    if row is None:
        return None
    if row[0] != base.version_id:
        raise VersionChangedError(str(base.dataset_id))
    previous = {c.column_name: c for c in list_columns(conn, user_id=user_id, version=base)}
    next_row = conn.execute(_NEXT_VERSION_NO_SQL, (base.dataset_id,)).fetchone()
    version_no = int(next_row[0]) if next_row else base.version_no + 1
    profile = new.profile
    conn.execute(
        _INSERT_PREPARED_VERSION_SQL,
        (
            new.version_id,
            base.dataset_id,
            version_no,
            base.version_id,
            new.parquet_path,
            profile.row_count,
            profile.column_count,
            new.file_size_bytes,
            Jsonb(profile.model_dump(mode="json"), dumps=_strict_dumps),
            Jsonb(new.prep_steps, dumps=_strict_dumps),
        ),
    )
    columns: list[DatasetColumn] = []
    rows = []
    for c in profile.columns:
        role, description, unit = _carried_column(c, previous.get(c.name))
        derivation = new.derived.get(c.name)
        if derivation is not None:
            # A derived column's role is set by its step (PRD 10.8), never left to confirm.
            role = new.roles.get(c.name, DERIVED_ROLE)
        confidence = round(c.role_confidence, 3)
        rows.append(
            (
                new.version_id,
                c.position,
                c.name,
                c.source_name,
                c.inferred_type,
                c.suggested_role,
                c.role_confidence,
                role,
                description,
                unit,
                c.null_count,
                c.distinct_count,
                Jsonb(c.sample_values, dumps=_strict_dumps),
                derivation is not None,
                Jsonb(derivation, dumps=_strict_dumps) if derivation is not None else None,
            )
        )
        columns.append(
            DatasetColumn(
                position=c.position,
                column_name=c.name,
                source_name=c.source_name,
                inferred_type=c.inferred_type,
                suggested_role=c.suggested_role,
                role_confidence=confidence,
                needs_confirmation=_needs_confirmation(confidence, role),
                confirmed_role=role,
                description=description,
                unit=unit,
                is_derived=derivation is not None,
                derivation=derivation,
            )
        )
    with conn.cursor() as cursor:
        cursor.executemany(_INSERT_PREPARED_COLUMN_SQL, rows)
    conn.execute(_VERSION_READY_SQL, (new.version_id, base.dataset_id))
    if (
        conn.execute(_SWITCH_CURRENT_SQL, (new.version_id, base.dataset_id, user_id)).fetchone()
        is None
    ):
        raise RuntimeError("dataset row missing after lock")  # pragma: no cover - locked above
    return PreparedVersion(version_no, columns)


def next_version_no(
    conn: psycopg.Connection, *, user_id: UUID, version: DatasetVersionRef
) -> int | None:
    """The number the next version of the user's own non-demo dataset would get (highest + 1):
    what a preview shows; the number an apply returns is the final one (TD-077). None when the
    dataset is not the user's own (or is gone)."""
    row = conn.execute(_NEXT_OWN_VERSION_NO_SQL, (version.dataset_id, user_id)).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def switch_current_version(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    dataset_id: UUID,
    version_id: UUID,
    expected_version_id: UUID,
) -> DatasetVersionRef | None:
    """Make a ready version of the user's own non-demo dataset its current version (TD-077),
    in the caller's transaction, and return the new current version.

    Takes the same row lock as create_prepared_version, so a switch and an apply at the same
    moment cannot both win. A version that is already current changes nothing, even when
    expected_version_id is stale (owner decision 2026-12-28: a retried request succeeds).
    Raises VersionChangedError when the current version is no longer expected_version_id.
    Returns None when the dataset is not the user's own ready non-demo dataset, or the version
    is not a ready version of it. Nothing is copied or deleted: each version keeps its own
    column roles, descriptions and units.
    """
    row = conn.execute(_LOCK_CURRENT_SQL, (dataset_id, user_id)).fetchone()
    if row is None:
        return None
    if row[0] != version_id:
        if row[0] != expected_version_id:
            raise VersionChangedError(str(dataset_id))
        if conn.execute(_TARGET_VERSION_SQL, (version_id, dataset_id)).fetchone() is None:
            return None
        if conn.execute(_SWITCH_CURRENT_SQL, (version_id, dataset_id, user_id)).fetchone() is None:
            raise RuntimeError("dataset row missing after lock")  # pragma: no cover - locked
    return get_readable_dataset(conn, user_id=user_id, dataset_id=dataset_id)
