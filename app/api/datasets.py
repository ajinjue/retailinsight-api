"""Dataset routes: upload, preview, profile, column roles and delete (PRD FR-05 to FR-11).

Reads are allowed for the owner and for demo datasets; every write is owner-only and refused
for guests. A dataset the user may not use answers 404, exactly like a missing one.
"""

from __future__ import annotations

import io
import logging
from typing import Any
from uuid import UUID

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
    delete_dataset,
    get_owned_dataset,
    get_readable_dataset,
    list_columns,
    update_columns,
)
from app.errors import (
    DailyLimitError,
    GuestNotAllowedError,
    InvalidFileError,
    InvalidParametersError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.ingestion.pipeline import prepare_upload, store_and_register
from app.ingestion.validate import MB
from app.profiling.jsonsafe import to_json_value
from app.schemas.datasets import (
    ColumnsUpdateRequest,
    ColumnsUpdateResponse,
    DatasetProfile,
    DatasetUploadResponse,
    PreviewColumn,
    PreviewResponse,
    ProfileResponse,
)
from app.schemas.errors import ErrorResponse
from app.storage import StorageClient, StorageError
from app.usage import record_upload

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/datasets",
    tags=["datasets"],
    # Validation errors use the Appendix C shape (app/errors.py), not FastAPI's default body.
    responses={422: {"model": ErrorResponse, "description": "Invalid parameters"}},
)

PREVIEW_ROWS = 50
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


def _registered(user: AuthenticatedUser) -> None:
    if user.is_anonymous:
        raise GuestNotAllowedError(GUEST_MESSAGE)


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
    _registered(user)
    settings, database, storage = _settings(request), _database(request), _storage(request)
    with database.connection() as conn:
        counts = record_upload(conn, user_id=user.id)  # reserved before anything is stored
    if counts.uploads > settings.daily_uploads:
        raise DailyLimitError(
            f"You've reached today's upload limit ({settings.daily_uploads}). "
            "It resets at midnight UTC."
        )
    prepared = prepare_upload(file.filename, _read_upload(file, settings), settings)
    registered = store_and_register(prepared, user_id=user.id, database=database, storage=storage)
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


def _preview_rows(data: bytes) -> list[list[Any]]:
    """The first rows of a stored Parquet file; an unreadable file is a degraded 503."""
    try:
        parquet = pq.ParquetFile(io.BytesIO(data))
        batch = next(parquet.iter_batches(batch_size=PREVIEW_ROWS), None)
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
        rows = _preview_rows(data)
    return PreviewResponse(
        dataset_id=version.dataset_id,
        version_id=version.version_id,
        row_count=version.row_count or 0,
        columns=[PreviewColumn(name=c.column_name, inferred_type=c.inferred_type) for c in columns],
        rows=rows,
    )


@router.get("/{dataset_id}/profile", responses=_NOT_FOUND)
def get_profile(user: CurrentUser, request: Request, dataset_id: UUID) -> ProfileResponse:
    version = _readable(request, user, dataset_id)
    with _database(request).connection() as conn:
        columns = list_columns(conn, user_id=user.id, version=version)
    if version.profile_json is None:  # pragma: no cover - ready versions always have one
        raise NotFoundError
    return ProfileResponse(
        dataset_id=version.dataset_id,
        version_id=version.version_id,
        profile=DatasetProfile.model_validate(version.profile_json),
        columns=columns,
    )


@router.patch("/{dataset_id}/columns", responses=_NOT_FOUND | _GUEST)
def patch_columns(
    user: CurrentUser, request: Request, dataset_id: UUID, body: ColumnsUpdateRequest
) -> ColumnsUpdateResponse:
    _registered(user)
    with _database(request).connection() as conn:
        version = get_owned_dataset(conn, user_id=user.id, dataset_id=dataset_id)
        if version is None:
            raise NotFoundError
        try:
            update_columns(conn, user_id=user.id, version=version, updates=body.columns)
        except UnknownColumnError as exc:
            raise InvalidParametersError(
                "Invalid request: check columns (a column name is not in this dataset)."
            ) from exc
        columns = list_columns(conn, user_id=user.id, version=version)
    return ColumnsUpdateResponse(
        dataset_id=version.dataset_id, version_id=version.version_id, columns=columns
    )


@router.delete(
    "/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_NOT_FOUND | _GUEST
)
def remove_dataset(user: CurrentUser, request: Request, dataset_id: UUID) -> Response:
    _registered(user)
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
