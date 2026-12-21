"""A dataset version's DataFrame from its Parquet file, with a small LRU cache by version id.

Kept out of app/analytics, whose tools are pure functions without I/O. Ownership is checked
through the app/db repository (the user's own dataset, or a demo dataset for reads) on every
call, before the cache is consulted: a cached frame is never returned to a user who may not
read it. Versions are immutable (one Parquet file per version), so the version id is a safe key.

The cache holds at most FRAME_CACHE_ENTRIES frames because Render's instance has 512 MB: a
2,000,000-cell frame (the max_cells limit; half text, half numbers) measured about 33 MB, so the
cache stays near 100 MB even when every entry is a worst-case dataset.
Cached frames are shared between requests; pandas copy-on-write keeps a caller's change from
reaching the cached copy, and tools never modify their input.
"""

from __future__ import annotations

import io
import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass
from uuid import UUID

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app.db import Database
from app.db.repositories.business_profiles import BusinessSettings, get_business_settings
from app.db.repositories.datasets import (
    DatasetVersionRef,
    get_owned_dataset,
    get_readable_dataset,
    get_readable_version,
    list_columns,
)
from app.errors import NotFoundError, ServiceUnavailableError
from app.schemas.datasets import DatasetColumn
from app.storage import StorageClient

logger = logging.getLogger(__name__)

FRAME_CACHE_ENTRIES = 3


@dataclass(frozen=True)
class LoadedDataset:
    version: DatasetVersionRef
    columns: list[DatasetColumn]
    frame: pd.DataFrame
    business: BusinessSettings  # time zone, locale and currency of the owner's profile


class FrameCache:
    """Least-recently-used frames by version id; thread-safe (routes run in a thread pool)."""

    def __init__(self, max_entries: int = FRAME_CACHE_ENTRIES) -> None:
        if max_entries < 1:
            raise ValueError("the frame cache needs at least one entry")
        self._max = max_entries
        self._frames: OrderedDict[UUID, pd.DataFrame] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._frames)

    def get(self, version_id: UUID) -> pd.DataFrame | None:
        with self._lock:
            frame = self._frames.get(version_id)
            if frame is not None:
                self._frames.move_to_end(version_id)
            return frame

    def put(self, version_id: UUID, frame: pd.DataFrame) -> None:
        with self._lock:
            self._frames[version_id] = frame
            self._frames.move_to_end(version_id)
            while len(self._frames) > self._max:
                self._frames.popitem(last=False)


def read_parquet_frame(data: bytes) -> pd.DataFrame:
    """The typed DataFrame stored by the upload pipeline; an unreadable file is a 503."""
    try:
        return pq.read_table(io.BytesIO(data)).to_pandas()
    except (pa.ArrowException, OSError) as exc:
        logger.warning("stored parquet file could not be read: %s", type(exc).__name__)
        raise ServiceUnavailableError(
            "This dataset's file could not be read. Please try again later."
        ) from exc


def load_dataset(
    *,
    database: Database,
    storage: StorageClient,
    cache: FrameCache,
    user_id: UUID,
    dataset_id: UUID,
) -> LoadedDataset:
    """The current version of a dataset the user may read: columns, frame, business settings.

    Raises NotFoundError for a missing dataset or one the user may not read (also when its
    frame is cached), StorageObjectMissingError (404) for a missing file, and
    ServiceUnavailableError for Storage, database or unreadable-file failures.
    """
    with database.connection() as conn:
        version = get_readable_dataset(conn, user_id=user_id, dataset_id=dataset_id)
        if version is None:
            raise NotFoundError
        columns = list_columns(conn, user_id=user_id, version=version)
        business = get_business_settings(conn, user_id=user_id, dataset_id=dataset_id)
    frame = _frame(storage, cache, version)
    return LoadedDataset(version=version, columns=columns, frame=frame, business=business)


def load_owned_dataset(
    *,
    database: Database,
    storage: StorageClient,
    cache: FrameCache,
    user_id: UUID,
    dataset_id: UUID,
) -> LoadedDataset:
    """The current version of the user's own non-demo dataset (for preparation), as
    load_dataset; a demo dataset or another user's dataset is NotFoundError."""
    with database.connection() as conn:
        version = get_owned_dataset(conn, user_id=user_id, dataset_id=dataset_id)
        if version is None:
            raise NotFoundError
        columns = list_columns(conn, user_id=user_id, version=version)
        business = get_business_settings(conn, user_id=user_id, dataset_id=dataset_id)
    frame = _frame(storage, cache, version)
    return LoadedDataset(version=version, columns=columns, frame=frame, business=business)


def load_version(
    *,
    database: Database,
    storage: StorageClient,
    cache: FrameCache,
    user_id: UUID,
    version_id: UUID,
) -> LoadedDataset:
    """A given version (current or not) of a dataset the user may read, as load_dataset; used
    to re-run a saved answer's tool on the version it was answered from. The same errors."""
    with database.connection() as conn:
        version = get_readable_version(conn, user_id=user_id, version_id=version_id)
        if version is None:
            raise NotFoundError
        columns = list_columns(conn, user_id=user_id, version=version)
        business = get_business_settings(conn, user_id=user_id, dataset_id=version.dataset_id)
    frame = _frame(storage, cache, version)
    return LoadedDataset(version=version, columns=columns, frame=frame, business=business)


def _frame(storage: StorageClient, cache: FrameCache, version: DatasetVersionRef) -> pd.DataFrame:
    """The version's frame from the cache, or read from Storage and cached (after the access
    check of the caller's read)."""
    if version.parquet_path is None:  # pragma: no cover - ready versions always have one
        raise NotFoundError
    frame = cache.get(version.version_id)
    if frame is None:
        frame = read_parquet_frame(storage.download(version.parquet_path))
        cache.put(version.version_id, frame)
    return frame
