"""The upload pipeline (PRD 11.4): validate, parse, profile, store, then register.

Parsing and profiling run for one upload at a time per process (memory on small hosts); a
second upload waits up to PARSE_WAIT_S (a setting) and then gets a 503 with Retry-After. Files are
stored before any database row exists, and the dataset, version 1 and its columns are written
in one transaction. If anything fails after the first file is sent, every file that may have
been written is deleted again, so a failed upload leaves no rows and no files.
"""

from __future__ import annotations

import io
import logging
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq

from app.config import Settings
from app.db import Database
from app.db.repositories.datasets import (
    NewDataset,
    create_dataset_with_version,
    new_dataset_columns,
)
from app.errors import InvalidFileError, ServiceUnavailableError
from app.ingestion.csv_reader import read_csv
from app.ingestion.filenames import dataset_name, safe_filename
from app.ingestion.validate import UploadKind, check_upload
from app.ingestion.xlsx_reader import read_xlsx
from app.profiling import ProfiledTable, profile_table
from app.schemas.datasets import DatasetColumn
from app.storage import StorageClient, StorageError, original_key, parquet_key

logger = logging.getLogger(__name__)

_parse_slot = threading.BoundedSemaphore(1)


class ParseSlotBusyError(ServiceUnavailableError):
    """Another upload holds the parse slot: this one was not parsed (the route gives the
    upload back, TD-022)."""


UPLOAD_BUSY_MESSAGE = "Another upload is being processed. Please try again in a few seconds."


@contextmanager
def parse_slot(busy_message: str, settings: Settings) -> Iterator[None]:
    """Hold the process's one slot for heavy pandas work (uploads and data preparation);
    ParseSlotBusyError (503 with Retry-After PARSE_RETRY_AFTER_S) after waiting PARSE_WAIT_S."""
    if not _parse_slot.acquire(timeout=settings.parse_wait_s):
        logger.warning("waited too long for the parse slot")
        raise ParseSlotBusyError(
            busy_message,
            retry_after=settings.parse_retry_after_s,
            headers={"Retry-After": str(settings.parse_retry_after_s)},
        )
    try:
        yield
    finally:
        _parse_slot.release()


CONTENT_TYPES = {
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
PARQUET_CONTENT_TYPE = "application/vnd.apache.parquet"


@dataclass(frozen=True)
class PreparedUpload:
    kind: UploadKind
    original_filename: str
    name: str
    data: bytes
    profiled: ProfiledTable
    parquet: bytes


@dataclass(frozen=True)
class RegisteredUpload:
    dataset_id: UUID
    version_id: UUID
    created_at: datetime
    columns: list[DatasetColumn]  # as written in the committed transaction


def to_parquet(table: ProfiledTable) -> bytes:
    try:
        arrow = pa.Table.from_pandas(table.frame, preserve_index=False)
    except (pa.ArrowInvalid, pa.ArrowTypeError) as exc:
        raise InvalidFileError("Some values in this file could not be stored.") from exc
    buffer = io.BytesIO()
    pq.write_table(arrow, buffer, compression="snappy")
    return buffer.getvalue()


def prepare_upload(
    filename: str | None, data: bytes, settings: Settings, *, kind: UploadKind | None = None
) -> PreparedUpload:
    """Validate (unless the caller passes the kind check_upload gave), parse, profile and
    convert in memory; nothing is stored."""
    if kind is None:
        kind = check_upload(filename, data, settings)
    with parse_slot(UPLOAD_BUSY_MESSAGE, settings):
        raw = read_xlsx(data, settings) if kind.file_type == "xlsx" else read_csv(data, settings)
        profiled = profile_table(raw)
        parquet = to_parquet(profiled)
    original = safe_filename(filename)
    return PreparedUpload(kind, original, dataset_name(original), data, profiled, parquet)


def _remove_files(storage: StorageClient, keys: list[str]) -> None:
    try:
        storage.delete(keys)
    except StorageError:
        # The upload has already failed; its error is what the client gets. The leftover
        # files are logged for clean-up (docs/tech-debt.md TD-021).
        logger.exception("could not remove the files of a failed upload")


def store_and_register(
    prepared: PreparedUpload, *, user_id: UUID, database: Database, storage: StorageClient
) -> RegisteredUpload:
    dataset_id, version_id = uuid.uuid4(), uuid.uuid4()
    original = original_key(user_id, dataset_id, prepared.kind.extension)
    parquet = parquet_key(user_id, dataset_id, 1)
    attempted: list[str] = []
    try:
        attempted.append(original)  # before the call: a timed-out upload may still land
        storage.upload(original, prepared.data, CONTENT_TYPES[prepared.kind.extension])
        attempted.append(parquet)
        storage.upload(parquet, prepared.parquet, PARQUET_CONTENT_TYPE)
        new = NewDataset(
            dataset_id=dataset_id,
            version_id=version_id,
            name=prepared.name,
            original_filename=prepared.original_filename,
            file_type=prepared.kind.file_type,
            original_path=original,
            parquet_path=parquet,
            file_size_bytes=len(prepared.data),
            profile=prepared.profiled.profile,
        )
        columns = new_dataset_columns(new)  # built before the commit: nothing after it can fail
        with database.connection() as conn:
            created_at = create_dataset_with_version(conn, user_id=user_id, new=new)
    except Exception:
        _remove_files(storage, attempted)
        raise
    return RegisteredUpload(dataset_id, version_id, created_at, columns)
