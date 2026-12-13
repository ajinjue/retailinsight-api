"""Seeding the fake database for question tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from app.db import Database
from app.db.repositories.conversations import create_conversation
from tests.fakes import FakeDatasetDb


def seed_dataset(
    db: FakeDatasetDb, user_id: uuid.UUID, *, demo: bool = False, parquet_path: str = "x.parquet"
) -> tuple[uuid.UUID, uuid.UUID]:
    """A ready dataset with one ready version, written straight into the fake's state."""
    dataset_id, version_id = uuid.uuid4(), uuid.uuid4()
    db.state.datasets[dataset_id] = {
        "id": dataset_id,
        "user_id": user_id,
        "business_profile_id": None,
        "name": "sales",
        "original_filename": "sales.csv",
        "file_type": "csv",
        "is_demo": demo,
        "status": "ready",
        "current_version_id": version_id,
        "created_at": datetime.now(UTC),
    }
    db.state.versions[version_id] = {
        "id": version_id,
        "dataset_id": dataset_id,
        "version_no": 1,
        "kind": "original",
        "original_path": "x.csv",
        "parquet_path": parquet_path,
        "row_count": 3,
        "column_count": 2,
        "file_size_bytes": 10,
        "profile_json": {"columns": []},
        "status": "ready",
    }
    return dataset_id, version_id


def seed_conversation(database: Database, user_id: uuid.UUID, dataset_id: uuid.UUID) -> uuid.UUID:
    with database.connection() as conn:
        conversation_id = create_conversation(
            conn, user_id=user_id, dataset_id=dataset_id, is_guest=False
        )
    assert conversation_id is not None
    return conversation_id


def message_rows(db: FakeDatasetDb, **match: Any) -> list[dict[str, Any]]:
    return [m for m in db.state.messages if all(m[k] == v for k, v in match.items())]
