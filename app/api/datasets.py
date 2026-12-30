"""Dataset routes: upload, preview, profile, column roles, switching the current version
(TD-077) and delete (PRD FR-05 to FR-11).

Reads are allowed for the owner and for demo datasets; every write is owner-only and refused
for guests. A dataset the user may not use answers 404, exactly like a missing one.
"""

from __future__ import annotations

import io
import logging
import re
from datetime import date
from typing import Any
from uuid import UUID

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
from fastapi import APIRouter, Request, Response, UploadFile, status

from app.auth import CurrentUser
from app.auth.verifier import AuthenticatedUser
from app.config import Settings
from app.db import Database
from app.db.repositories.datasets import (
    DatasetVersionRef,
    UnknownColumnError,
    VersionChangedError,
    delete_dataset,
    get_owned_dataset,
    get_readable_dataset,
    list_columns,
    switch_current_version,
    update_columns,
)
from app.errors import (
    DailyLimitError,
    DatasetChangedError,
    FileTooLargeError,
    GuestNotAllowedError,
    InvalidFileError,
    InvalidParametersError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.ingestion.pipeline import ParseSlotBusyError, prepare_upload, store_and_register
from app.ingestion.validate import MB, check_upload
from app.profiling.jsonsafe import to_json_value
from app.profiling.roles import role_fits_type
from app.schemas.datasets import (
    ColumnsUpdateRequest,
    ColumnsUpdateResponse,
    DatasetColumn,
    DatasetProfile,
    DatasetUploadResponse,
    PreviewColumn,
    PreviewResponse,
    ProfileResponse,
    SwitchVersionRequest,
)
from app.schemas.errors import ErrorResponse
from app.storage import StorageClient, StorageError
from app.usage import refund_upload, reserve_upload, utc_today

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/datasets",
    tags=["datasets"],
    # Validation errors use the Appendix C shape (app/errors.py), not FastAPI's default body.
    responses={422: {"model": ErrorResponse, "description": "Invalid parameters"}},
)

# PATCH /columns is parsed before the token is verified, so its body is capped first (TD-048,
# app/upload_limit.py). The largest valid body: MAX_COLUMN_UPDATES columns, each with at most
# 740 characters of text (name 200, description 500, unit 40). JSON may escape a character
# outside the BMP as a 12-byte surrogate pair, so about 9 KB per column and 0.9 MB in all;
# tests/test_datasets_api.py checks that this body fits under the cap.
COLUMNS_PATH = re.compile(r"/api/datasets/[^/]+/columns")
MAX_COLUMNS_BODY = 1024 * 1024
# PATCH /api/datasets/{id} (switch the current version) carries two ids; its body is capped
# before the token is verified, like the other JSON bodies.
DATASET_PATH = re.compile(r"/api/datasets/[^/]+")
MAX_SWITCH_BODY = 4 * 1024
SWITCH_CHANGED_MESSAGE = (
    "This dataset's current version changed in another window. Reload the dataset and try again."
)
PREVIEW_MAX_TEXT = 1_000  # characters per preview text cell
GUEST_MESSAGE = (
    "Guests can explore the sample dataset. Create a free account to upload, clean and enrich "
    "your own data."
)


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


_NOT_FOUND: dict[int | str, dict[str, Any]] = {404: _error("Missing, or not the user's dataset")}
_GUEST: dict[int | str, dict[str, Any]] = {403: _error("Guests may not change datasets")}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


def _storage(request: Request) -> StorageClient:
    storage: StorageClient = request.app.state.storage
    return storage


def require_registered(user: AuthenticatedUser) -> None:
    if user.is_anonymous:
        raise GuestNotAllowedError(GUEST_MESSAGE)


def give_back_upload(database: Database, user_id: UUID, day: date, exc: Exception) -> None:
    """Refund one upload after a failure; a failed refund is logged and the original error
    still reaches the client."""
    try:
        with database.connection() as conn:
            if not refund_upload(conn, user_id=user_id, day=day):
                logger.warning("upload refund found nothing to give back")
    except Exception:
        logger.exception("could not give back an upload after %s", type(exc).__name__)


def _read_upload(file: UploadFile, settings: Settings) -> bytes:
    limit = max(settings.max_csv_mb, settings.max_xlsx_mb) * MB
    data = file.file.read(limit + 1)
    if not isinstance(data, bytes):  # pragma: no cover - UploadFile is always binary
        raise InvalidFileError
    return data


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses={
        400: _error("Wrong type, corrupted, empty, macro-enabled, too many columns or cells"),
        403: _GUEST[403],
        413: _error("Size or row limit exceeded"),
        429: _error("Daily upload limit reached"),
    },
)
def upload_dataset(user: CurrentUser, request: Request, file: UploadFile) -> DatasetUploadResponse:
    require_registered(user)
    settings, database, storage = _settings(request), _database(request), _storage(request)
    day = utc_today()  # a refund gives the upload back on the day it was counted
    with database.connection() as conn:  # reserved before anything is stored
        reserved = reserve_upload(conn, user_id=user.id, day=day, limit=settings.daily_uploads)
    if reserved is None:  # nothing was counted, so the count never passes the limit (TD-022)
        raise DailyLimitError(
            f"You've reached today's upload limit ({settings.daily_uploads}). "
            "It resets at midnight UTC."
        )
    # TD-022: an upload is given back only when no parse ran or the service failed. A 400 the
    # user must fix still counts (owner decision, 2026-12-05), and so does anything raised by
    # the parse (the row-limit 413, an unexpected error): a refund there would let one user
    # repeat full parses, which hold the one parse slot, without limit (security review M1).
    data = _read_upload(file, settings)
    try:
        kind = check_upload(file.filename, data, settings)  # cheap: before any parse
    except FileTooLargeError as exc:  # over the file-size cap
        give_back_upload(database, user.id, day, exc)
        raise
    try:
        prepared = prepare_upload(file.filename, data, settings, kind=kind)
    except ParseSlotBusyError as exc:  # no parse ran
        give_back_upload(database, user.id, day, exc)
        raise
    try:
        registered = store_and_register(
            prepared, user_id=user.id, database=database, storage=storage
        )
    except (ServiceUnavailableError, psycopg.Error) as exc:
        # Storage or database (503, or 500 for a database error that is not a lost
        # connection): store_and_register removed what it wrote, so nothing was kept. Any
        # other error after the parse counts, like one raised by the parse (security review).
        give_back_upload(database, user.id, day, exc)
        raise
    # Committed: the response is built from what was just written, never re-read, so a failing
    # database cannot turn a stored upload into an error that invites a duplicate (TD-027).
    return DatasetUploadResponse(
        dataset_id=registered.dataset_id,
        version_id=registered.version_id,
        name=prepared.name,
        original_filename=prepared.original_filename,
        file_type=prepared.kind.file_type,
        status="ready",
        created_at=registered.created_at,
        profile=prepared.profiled.profile,
        columns=registered.columns,
    )


def _readable(request: Request, user: AuthenticatedUser, dataset_id: UUID) -> DatasetVersionRef:
    with _database(request).connection() as conn:
        version = get_readable_dataset(conn, user_id=user.id, dataset_id=dataset_id)
    if version is None:
        raise NotFoundError
    return version


def _preview_rows(data: bytes, limit: int) -> list[list[Any]]:
    """The first rows (PREVIEW_ROWS, a setting) of a stored Parquet file; an unreadable file is
    a degraded 503."""
    try:
        parquet = pq.ParquetFile(io.BytesIO(data))
        batch = next(parquet.iter_batches(batch_size=limit), None)
    except (pa.ArrowException, OSError) as exc:
        logger.warning("stored parquet file could not be read: %s", type(exc).__name__)
        raise ServiceUnavailableError(
            "This dataset's file could not be read. Please try again later."
        ) from exc
    if batch is None:
        return []
    names = batch.schema.names
    return [
        [to_json_value(record[name], max_text=PREVIEW_MAX_TEXT) for name in names]
        for record in batch.to_pylist()
    ]


@router.get("/{dataset_id}/preview", responses=_NOT_FOUND)
def preview_dataset(user: CurrentUser, request: Request, dataset_id: UUID) -> PreviewResponse:
    version = _readable(request, user, dataset_id)
    with _database(request).connection() as conn:
        columns = list_columns(conn, user_id=user.id, version=version)
    rows: list[list[Any]] = []
    if version.parquet_path:
        data = _storage(request).download(version.parquet_path)  # missing object: 404
        rows = _preview_rows(data, _settings(request).preview_rows)
    return PreviewResponse(
        dataset_id=version.dataset_id,
        version_id=version.version_id,
        version_no=version.version_no,
        row_count=version.row_count or 0,
        columns=[PreviewColumn(name=c.column_name, inferred_type=c.inferred_type) for c in columns],
        rows=rows,
    )


def _profile_response(version: DatasetVersionRef, columns: list[DatasetColumn]) -> ProfileResponse:
    if version.profile_json is None:  # pragma: no cover - ready versions always have one
        raise NotFoundError
    return ProfileResponse(
        dataset_id=version.dataset_id,
        version_id=version.version_id,
        version_no=version.version_no,
        profile=DatasetProfile.model_validate(version.profile_json),
        columns=columns,
    )


@router.get("/{dataset_id}/profile", responses=_NOT_FOUND)
def get_profile(user: CurrentUser, request: Request, dataset_id: UUID) -> ProfileResponse:
    version = _readable(request, user, dataset_id)
    with _database(request).connection() as conn:
        columns = list_columns(conn, user_id=user.id, version=version)
    return _profile_response(version, columns)


@router.patch(
    "/{dataset_id}",
    responses=_NOT_FOUND
    | _GUEST
    | {409: _error("The current version is no longer expected_version_id")},
)
def switch_version(
    user: CurrentUser, request: Request, dataset_id: UUID, body: SwitchVersionRequest
) -> ProfileResponse:
    """Make another ready version of the user's own dataset current (TD-077) and return its
    profile, as GET profile does. Nothing is copied or deleted, and it is not an upload."""
    require_registered(user)
    with _database(request).connection() as conn:
        try:
            version = switch_current_version(
                conn,
                user_id=user.id,
                dataset_id=dataset_id,
                version_id=body.current_version_id,
                expected_version_id=body.expected_version_id,
            )
        except VersionChangedError as exc:
            raise DatasetChangedError(SWITCH_CHANGED_MESSAGE) from exc
        if version is None:
            raise NotFoundError
        columns = list_columns(conn, user_id=user.id, version=version)
    return _profile_response(version, columns)


UNKNOWN_COLUMN_MESSAGE = "Invalid request: check columns (a column name is not in this dataset)."
ROLE_TYPE_MESSAGE = (
    "Invalid request: check columns (a role does not fit its column: amount, price, quantity, "
    "cost, discount, profit and margin roles need a number column, and the date role a date "
    "column)."
)


DERIVED_ROLE_MESSAGE = (
    "Invalid request: check columns (a column added by Enrich keeps the role Enrich gave it; "
    "its description and unit can be changed)."
)


def _check_roles_fit(columns: list[DatasetColumn], body: ColumnsUpdateRequest) -> None:
    """422 when a confirmed role does not fit its column's inferred type (TD-034) or is set on
    a column Enrich derived (its role is set by its step, PRD 10.8); unknown names are left to
    update_columns, which gives its own message."""
    types = {c.column_name: c.inferred_type for c in columns}
    derived = {c.column_name for c in columns if c.is_derived}
    for update in body.columns:
        if "confirmed_role" in update.model_fields_set and update.column_name in derived:
            raise InvalidParametersError(DERIVED_ROLE_MESSAGE)
        role, inferred = update.confirmed_role, types.get(update.column_name)
        if role is not None and inferred is not None and not role_fits_type(role, inferred):
            raise InvalidParametersError(ROLE_TYPE_MESSAGE)


@router.patch("/{dataset_id}/columns", responses=_NOT_FOUND | _GUEST)
def patch_columns(
    user: CurrentUser, request: Request, dataset_id: UUID, body: ColumnsUpdateRequest
) -> ColumnsUpdateResponse:
    require_registered(user)
    with _database(request).connection() as conn:
        version = get_owned_dataset(conn, user_id=user.id, dataset_id=dataset_id)
        if version is None:
            raise NotFoundError
        _check_roles_fit(list_columns(conn, user_id=user.id, version=version), body)
        try:
            update_columns(conn, user_id=user.id, version=version, updates=body.columns)
        except UnknownColumnError as exc:
            raise InvalidParametersError(UNKNOWN_COLUMN_MESSAGE) from exc
        columns = list_columns(conn, user_id=user.id, version=version)
    return ColumnsUpdateResponse(
        dataset_id=version.dataset_id, version_id=version.version_id, columns=columns
    )


@router.delete(
    "/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_NOT_FOUND | _GUEST
)
def remove_dataset(user: CurrentUser, request: Request, dataset_id: UUID) -> Response:
    require_registered(user)
    with _database(request).connection() as conn:
        paths = delete_dataset(conn, user_id=user.id, dataset_id=dataset_id)
        if paths is None:
            raise NotFoundError
    # The rows are committed first: a dataset must never stay ready without its files. If the
    # files cannot be removed now, they are logged for clean-up (TD-021) and the dataset is
    # still gone for the user.
    try:
        _storage(request).delete(paths)
    except StorageError:
        logger.exception("could not remove the files of a deleted dataset")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
