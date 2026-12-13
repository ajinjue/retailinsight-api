"""Repository functions, checked fast with a recording stand-in for the psycopg connection.

The stand-in replaces only the external database driver. It proves each query is scoped by the
verified user_id and fully parameterised; the db-marked tests in test_db.py run the same
functions against the development database.
"""

from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.db.repositories.analysis_runs import NewAnalysisRun, insert_analysis_run
from app.db.repositories.conversations import create_conversation
from app.db.repositories.datasets import DatasetVersionRef, get_readable_version
from app.db.repositories.usage import get_usage_for_day, increment_usage


class RecordingConnection:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.row = row
        self.queries: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, query: str, params: tuple[Any, ...]) -> RecordingConnection:
        self.queries.append((query, params))
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.row


def test_usage_is_scoped_to_user_and_parameterised() -> None:
    user_id = uuid.uuid4()
    conn = RecordingConnection(row=(4, 2))
    usage = get_usage_for_day(conn, user_id=user_id, usage_date=date(2026, 11, 30))  # type: ignore[arg-type]
    assert (usage.questions, usage.uploads) == (4, 2)
    [(query, params)] = conn.queries
    assert "user_id = %s" in query
    assert str(user_id) not in query
    assert params == (user_id, date(2026, 11, 30))


def test_usage_without_row_is_zero() -> None:
    conn = RecordingConnection(row=None)
    usage = get_usage_for_day(conn, user_id=uuid.uuid4(), usage_date=date(2026, 11, 30))  # type: ignore[arg-type]
    assert (usage.questions, usage.uploads) == (0, 0)


def test_increment_is_one_parameterised_upsert_scoped_to_user() -> None:
    user_id = uuid.uuid4()
    conn = RecordingConnection(row=(5, 1))
    usage = increment_usage(conn, user_id=user_id, usage_date=date(2026, 12, 5), questions=1)  # type: ignore[arg-type]
    assert (usage.questions, usage.uploads) == (5, 1)
    [(query, params)] = conn.queries
    assert query.startswith("insert into public.usage_counters")
    assert "on conflict (user_id, usage_date) do update" in query
    assert "u.questions + excluded.questions" in query
    assert "returning questions, uploads" in query
    assert str(user_id) not in query
    assert params == (user_id, date(2026, 12, 5), 1, 0)


@pytest.mark.parametrize(("questions", "uploads"), [(0, 0), (-1, 1), (1, -1)])
def test_increment_rejects_empty_or_negative_increments(questions: int, uploads: int) -> None:
    conn = RecordingConnection(row=(0, 0))
    with pytest.raises(ValueError, match="increments"):
        increment_usage(
            conn,  # type: ignore[arg-type]
            user_id=uuid.uuid4(),
            usage_date=date(2026, 12, 5),
            questions=questions,
            uploads=uploads,
        )
    assert conn.queries == []


def test_increment_without_returned_row_raises() -> None:
    conn = RecordingConnection(row=None)
    with pytest.raises(RuntimeError):
        increment_usage(conn, user_id=uuid.uuid4(), usage_date=date(2026, 12, 5), uploads=1)  # type: ignore[arg-type]


def _ref_fields() -> dict[str, Any]:
    return {
        "dataset_id": uuid.uuid4(),
        "name": "sales",
        "is_demo": False,
        "version_id": uuid.uuid4(),
        "version_no": 1,
        "parquet_path": "datasets/u/d/v1.parquet",
        "row_count": 2,
        "profile_json": None,
    }


@pytest.mark.parametrize("issued_by", [object(), None, "datasets"])
def test_version_refs_cannot_be_made_outside_the_repository(issued_by: object) -> None:
    """TD-009: only an access-checked read can produce the ref the routes trust."""
    with pytest.raises(TypeError, match="issued only"):
        DatasetVersionRef(**_ref_fields(), issued_by=issued_by)


def test_readable_version_is_scoped_and_returns_an_issued_ref() -> None:
    user_id, fields = uuid.uuid4(), _ref_fields()
    row = tuple(fields.values())
    conn = RecordingConnection(row=row)
    ref = get_readable_version(conn, user_id=user_id, version_id=fields["version_id"])  # type: ignore[arg-type]
    assert ref is not None and ref.version_id == fields["version_id"]
    [(query, params)] = conn.queries
    assert "(d.user_id = %s or d.is_demo)" in query
    assert params == (fields["version_id"], user_id)
    assert (
        get_readable_version(
            RecordingConnection(row=None), user_id=user_id, version_id=uuid.uuid4()
        )
        is None
    )  # type: ignore[arg-type]


def test_conversation_insert_checks_access_in_the_statement() -> None:
    user_id, dataset_id, new_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    conn = RecordingConnection(row=(new_id,))
    created = create_conversation(conn, user_id=user_id, dataset_id=dataset_id, is_guest=False)  # type: ignore[arg-type]
    assert created == new_id
    [(query, params)] = conn.queries
    assert query.startswith("insert into public.conversations")
    assert "(d.user_id = %s or d.is_demo)" in query
    assert "(d.is_demo or not %s::boolean)" in query  # guests: the demo only
    assert params == (user_id, "New conversation", dataset_id, user_id, False)
    guest = RecordingConnection(row=None)
    assert create_conversation(guest, user_id=user_id, dataset_id=dataset_id, is_guest=True) is None  # type: ignore[arg-type]
    assert guest.queries[0][1] == (user_id, "New conversation", dataset_id, user_id, True)


def test_run_insert_checks_version_and_conversation_in_the_statement() -> None:
    user_id, version_id, conversation_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    run = NewAnalysisRun(
        version_id=version_id,
        tool_name="aggregate_metric",
        parameters={"a": 1},
        status="success",
        conversation_id=conversation_id,
    )
    conn = RecordingConnection(row=(uuid.uuid4(),))
    assert insert_analysis_run(conn, user_id=user_id, run=run) is not None  # type: ignore[arg-type]
    [(query, params)] = conn.queries
    assert "c.dataset_id = v.dataset_id" in query
    assert "(d.user_id = %s or d.is_demo)" in query
    assert str(user_id) not in query
    assert params.count(user_id) == 3
    assert insert_analysis_run(RecordingConnection(row=None), user_id=user_id, run=run) is None  # type: ignore[arg-type]


def test_only_the_datasets_repository_issues_version_refs() -> None:
    """Security review L1: the private key is never imported, so no ref skips the access check."""
    root = Path(__file__).resolve().parents[1]
    issuer = root / "app" / "db" / "repositories" / "datasets.py"
    offenders = [
        path.relative_to(root).as_posix()
        for folder in ("app", "scripts")
        for path in (root / folder).rglob("*.py")
        if path != issuer and "_ISSUED" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
    tests_using_key = [
        path.name
        for path in (root / "tests").rglob("*.py")
        if "_ISSUED" in path.read_text(encoding="utf-8") and path.name != "test_repositories.py"
    ]
    assert tests_using_key == []
