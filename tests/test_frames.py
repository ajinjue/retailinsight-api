"""app/frames: loading a version's DataFrame, ownership before every cache lookup, LRU bound.

Only external services are faked: Storage (FakeStorage through httpx.MockTransport) and
PostgreSQL (FakeDatasetDb at the pool level). Datasets are created by the real upload pipeline.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pytest

import app.db.pool
from app.db import Database
from app.db.repositories import datasets as repo
from app.errors import NotFoundError, ServiceUnavailableError
from app.frames import FrameCache, load_dataset
from app.ingestion.pipeline import prepare_upload, store_and_register
from app.storage import StorageClient, StorageObjectMissingError
from tests.conftest import make_settings
from tests.fakes import FakeDatasetDb, FakeStorage

CLEAN_CSV = (Path(__file__).parent / "fixtures" / "uploads" / "clean_crlf.csv").read_bytes()


@dataclass
class Env:
    database: Database
    db: FakeDatasetDb
    storage: StorageClient
    fake_storage: FakeStorage
    cache: FrameCache
    owner: uuid.UUID
    stranger: uuid.UUID

    def upload(self, content: bytes = CLEAN_CSV, user: uuid.UUID | None = None) -> uuid.UUID:
        settings = make_settings()
        prepared = prepare_upload("sales.csv", content, settings)
        registered = store_and_register(
            prepared, user_id=user or self.owner, database=self.database, storage=self.storage
        )
        return registered.dataset_id

    def load(self, dataset_id: uuid.UUID, user: uuid.UUID | None = None) -> pd.DataFrame:
        loaded = load_dataset(
            database=self.database,
            storage=self.storage,
            cache=self.cache,
            user_id=user or self.owner,
            dataset_id=dataset_id,
        )
        return loaded.frame

    def downloads(self) -> int:
        return sum(1 for method, _ in self.fake_storage.calls if method == "GET")

    def ownership_reads(self) -> int:
        return self.db.statements.count(repo._READABLE_SQL)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Env:
    db = FakeDatasetDb()
    monkeypatch.setattr(app.db.pool, "ConnectionPool", db)
    settings = make_settings()
    fake_storage = FakeStorage()
    return Env(
        database=Database(settings),
        db=db,
        storage=StorageClient(settings, transport=fake_storage.transport()),
        fake_storage=fake_storage,
        cache=FrameCache(settings.frame_cache_entries),
        owner=uuid.uuid4(),
        stranger=uuid.uuid4(),
    )


def test_loads_the_typed_frame_and_columns(env: Env) -> None:
    dataset_id = env.upload()
    loaded = load_dataset(
        database=env.database,
        storage=env.storage,
        cache=env.cache,
        user_id=env.owner,
        dataset_id=dataset_id,
    )
    assert len(loaded.frame) == 1000
    assert [c.column_name for c in loaded.columns] == list(loaded.frame.columns)
    assert loaded.version.dataset_id == dataset_id
    assert str(loaded.frame["quantity"].dtype) == "Int64"


def test_ownership_is_checked_on_every_call_including_cache_hits(env: Env) -> None:
    dataset_id = env.upload()
    env.load(dataset_id)
    env.load(dataset_id)
    assert env.downloads() == 1  # the second call was served from the cache
    assert env.ownership_reads() == 2  # but ownership was checked both times


def test_a_cached_frame_is_never_returned_to_another_user(env: Env) -> None:
    dataset_id = env.upload()
    env.load(dataset_id)
    assert len(env.cache) == 1
    with pytest.raises(NotFoundError) as caught:
        env.load(dataset_id, user=env.stranger)
    assert caught.value.status_code == 404
    assert env.downloads() == 1


def test_missing_dataset_is_not_found_before_storage(env: Env) -> None:
    with pytest.raises(NotFoundError):
        env.load(uuid.uuid4())
    assert env.downloads() == 0


def test_demo_datasets_are_readable_by_anyone(env: Env) -> None:
    dataset_id = env.upload()
    env.db.mark_demo(dataset_id)
    assert len(env.load(dataset_id, user=env.stranger)) == 1000


def test_cache_keeps_the_most_recently_used_versions(env: Env) -> None:
    env.cache = FrameCache(max_entries=2)
    first, second, third = env.upload(), env.upload(), env.upload()
    env.load(first)
    env.load(second)
    env.load(first)  # first is now the most recent
    env.load(third)  # evicts second
    assert len(env.cache) == 2
    downloads = env.downloads()
    env.load(first)
    assert env.downloads() == downloads
    env.load(second)
    assert env.downloads() == downloads + 1


def test_cache_bound_is_small_and_positive() -> None:
    assert make_settings().frame_cache_entries == 3
    with pytest.raises(ValueError, match="at least one"):
        FrameCache(max_entries=0)


def _parquet_key(env: Env, dataset_id: uuid.UUID) -> str:
    return f"datasets/{env.owner}/{dataset_id}/v1.parquet"


def test_missing_parquet_object_is_404(env: Env) -> None:
    dataset_id = env.upload()
    del env.fake_storage.objects[_parquet_key(env, dataset_id)]
    with pytest.raises(StorageObjectMissingError) as caught:
        env.load(dataset_id)
    assert (caught.value.status_code, caught.value.code) == (404, "not_found")
    assert len(env.cache) == 0


def test_corrupt_parquet_object_is_503_with_a_warning(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    dataset_id = env.upload()
    env.fake_storage.objects[_parquet_key(env, dataset_id)] = b"PAR1 broken"
    with caplog.at_level("WARNING"), pytest.raises(ServiceUnavailableError) as caught:
        env.load(dataset_id)
    assert caught.value.code == "service_unavailable"
    assert any("could not be read" in r.getMessage() for r in caplog.records)
    assert len(env.cache) == 0


def test_storage_and_database_failures_are_503(env: Env) -> None:
    dataset_id = env.upload()
    env.fake_storage.fail_download = True
    with pytest.raises(ServiceUnavailableError):
        env.load(dataset_id)
    env.fake_storage.fail_download = False
    env.load(dataset_id)
    env.db.fail_with_operational_error(repo._READABLE_SQL)
    with pytest.raises(ServiceUnavailableError):
        env.load(dataset_id)  # cached, but the ownership check still has to succeed
