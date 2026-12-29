"""Stand-ins for the external services the dataset routes use: Supabase Storage and PostgreSQL.

FakeStorage answers the Storage REST calls through httpx.MockTransport, so app/storage's real
client code runs. FakeDatasetDb stands in at the psycopg connection level and answers the SQL
statements of app/db/repositories (dispatching on their exact text), applying the same filters
in Python. Each pool checkout is one transaction: an exception rolls every change back, like
psycopg_pool does. tests/test_db_datasets.py runs the real SQL against the development
database (marker db).
"""

from __future__ import annotations

import copy
import json
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
from psycopg import errors as pg_errors

from app.db.repositories import analysis_runs as runs_repo
from app.db.repositories import business_profiles as profiles_repo
from app.db.repositories import conversations as conversations_repo
from app.db.repositories import daily_rows
from app.db.repositories import datasets as repo
from app.db.repositories import feedback as feedback_repo
from app.db.repositories import insights as insights_repo
from app.db.repositories import messages as messages_repo
from app.db.repositories import usage as usage_repo

STORAGE_PREFIX = "/storage/v1/object/"
# app/db/repositories/usage.py writes this query inline.
USAGE_SELECT_SQL = (
    "select questions, uploads from public.usage_counters where user_id = %s and usage_date = %s"
)


class FakeStorage:
    """The private bucket: objects by key, with switchable failures."""

    def __init__(self, bucket: str = "datasets") -> None:
        self.bucket = bucket
        self.objects: dict[str, bytes] = {}
        self.calls: list[tuple[str, str]] = []
        self.headers: list[httpx.Headers] = []
        self.upload_calls = 0
        self.fail_upload_on: int | None = None  # 1-based upload call that answers 500
        self.timeout_upload_on: int | None = None  # 1-based upload call that times out
        self.store_before_timeout = False  # the timed-out upload still lands
        self.fail_delete = False
        self.fail_download = False
        self.on_upload: Callable[[str], None] | None = None  # runs before an upload lands

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.headers.append(request.headers)
        path = request.url.path
        assert path.startswith(STORAGE_PREFIX + self.bucket), path
        key = path[len(STORAGE_PREFIX + self.bucket) + 1 :]
        self.calls.append((request.method, key))
        if request.method == "POST":
            return self._upload(request, key)
        if request.method == "GET":
            return self._download(key)
        if request.method == "DELETE":
            return self._delete(request)
        return httpx.Response(405)

    def _download(self, key: str) -> httpx.Response:
        if self.fail_download:
            return httpx.Response(500)
        if key not in self.objects:
            return httpx.Response(404)
        return httpx.Response(200, content=self.objects[key])

    def _delete(self, request: httpx.Request) -> httpx.Response:
        if self.fail_delete:
            return httpx.Response(503)
        for prefix in json.loads(request.content)["prefixes"]:
            self.objects.pop(prefix, None)
        return httpx.Response(200, json=[])

    def _upload(self, request: httpx.Request, key: str) -> httpx.Response:
        self.upload_calls += 1
        if self.on_upload is not None:
            self.on_upload(key)
        if self.upload_calls == self.timeout_upload_on:
            if self.store_before_timeout:
                self.objects[key] = request.content
            raise httpx.ReadTimeout("timed out", request=request)
        if self.upload_calls == self.fail_upload_on:
            return httpx.Response(500)
        if key in self.objects:
            return httpx.Response(409)
        self.objects[key] = request.content
        return httpx.Response(200, json={"Key": key})


@dataclass
class _Result:
    rows: list[tuple[Any, ...]] = field(default_factory=list)
    rowcount: int = -1

    def __post_init__(self) -> None:
        if self.rowcount == -1:
            self.rowcount = len(self.rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self.rows)


@dataclass
class DbState:
    datasets: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    versions: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    columns: list[dict[str, Any]] = field(default_factory=list)
    profiles: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)  # user id -> profile id
    usage: dict[uuid.UUID, tuple[int, int]] = field(default_factory=dict)
    guests: set[uuid.UUID] = field(default_factory=set)  # auth.users.is_anonymous
    # ops.daily_question_totals for the day (migration 012): kept by the trigger on every change
    # in questions, never lowered by removing a user's usage row.
    total_questions: int = 0
    total_guest_questions: int = 0
    # user id -> (timezone, locale, currency[, country, region]) of their business profile
    business: dict[uuid.UUID, tuple[Any, ...]] = field(default_factory=dict)
    runs: list[dict[str, Any]] = field(default_factory=list)
    conversations: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    messages: list[dict[str, Any]] = field(default_factory=list)
    # (run id, user id) -> {rating, comment}: public.answer_feedback
    feedback: dict[tuple[uuid.UUID, uuid.UUID], dict[str, Any]] = field(default_factory=dict)
    # insight id -> row: public.saved_insights
    insights: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    # user id -> the whole business profile row, for the routing context
    profile_text: dict[uuid.UUID, tuple[Any, ...]] = field(default_factory=dict)


def _json(value: Any) -> Any:
    obj = getattr(value, "obj", value)
    return json.loads(json.dumps(obj, allow_nan=False))  # what jsonb would store


class FakeDatasetConnection:
    def __init__(self, db: FakeDatasetDb) -> None:
        self.db = db
        self.failed = False  # a statement raised: the real transaction would be aborted

    @property
    def info(self) -> Any:
        status = psycopg.pq.TransactionStatus
        return SimpleNamespace(transaction_status=status.INERROR if self.failed else status.INTRANS)

    @property
    def state(self) -> DbState:
        return self.db.state

    @contextmanager
    def cursor(self) -> Iterator[FakeDatasetConnection]:
        yield self

    def executemany(self, query: str, rows: list[tuple[Any, ...]]) -> None:
        for row in rows:
            self.execute(query, row)

    def execute(self, query: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> _Result:
        try:
            return self._execute(query, params)
        except Exception:
            self.failed = True
            raise

    def _execute(self, query: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> _Result:
        self.db.statements.append(query)
        if query in self.db.fail_on:
            raise self.db.fail_on[query]()
        if query in self.db.before:  # a one-shot change of state, as if made concurrently
            self.db.before.pop(query)(self.db.state)
        if query.startswith("select set_config") and query not in self.db.handlers:
            return _Result([("",)])  # a setting the fake does not model (statement timeouts)
        handler = self.db.handlers.get(query)
        if handler is None:
            raise AssertionError(f"unexpected SQL: {query[:80]}")
        if isinstance(params, dict):
            return handler(self, **params)
        return handler(self, *params)

    # ----- usage -----

    def usage_select(self, user_id: uuid.UUID, _day: Any) -> _Result:
        row = self.state.usage.get(user_id)
        return _Result([row] if row else [])

    def usage_increment(
        self, user_id: uuid.UUID, _day: Any, questions: int, uploads: int
    ) -> _Result:
        if user_id in self.db.deleted_users:
            raise pg_errors.ForeignKeyViolation("usage_counters_user_id_fkey")
        q, u = self.state.usage.get(user_id, (0, 0))
        self.state.usage[user_id] = (q + questions, u + uploads)
        self._add_totals(user_id, questions)
        return _Result([self.state.usage[user_id]])

    def _add_totals(self, user_id: uuid.UUID, delta: int) -> None:
        """Migration 012's trigger: a change in questions moves the day's totals, never below 0."""
        self.state.total_questions = max(self.state.total_questions + delta, 0)
        if user_id in self.state.guests:
            self.state.total_guest_questions = max(self.state.total_guest_questions + delta, 0)

    def usage_reserve_upload(self, user_id: uuid.UUID, usage_date: Any, limit: int) -> _Result:
        """_RESERVE_UPLOAD_SQL: counts one upload only while below limit."""
        self.db.upload_days.append(usage_date)
        if user_id in self.db.deleted_users and limit > 0:
            raise pg_errors.ForeignKeyViolation("usage_counters_user_id_fkey")
        q, u = self.state.usage.get(user_id, (0, 0))
        if u >= limit:
            return _Result([])
        self.state.usage[user_id] = (q, u + 1)
        return _Result([self.state.usage[user_id]])

    def usage_refund_upload(self, user_id: uuid.UUID, day: Any) -> _Result:
        self.db.refund_days.append(day)
        q, u = self.state.usage.get(user_id, (0, 0))
        if user_id in self.db.deleted_users or u == 0:
            return _Result(rowcount=0)
        self.state.usage[user_id] = (q, u - 1)
        return _Result(rowcount=1)

    def usage_refund(self, user_id: uuid.UUID, day: Any) -> _Result:
        self.db.refund_days.append(day)
        q, u = self.state.usage.get(user_id, (0, 0))
        if user_id in self.db.deleted_users or q == 0:
            return _Result(rowcount=0)
        self.state.usage[user_id] = (q - 1, u)
        self._add_totals(user_id, -1)
        return _Result(rowcount=1)

    # ----- datasets -----

    def insert_dataset(self, *p: Any) -> _Result:
        dataset_id, user_id, profile_user, name, filename, file_type = p
        self.state.datasets[dataset_id] = {
            "id": dataset_id,
            "user_id": user_id,
            "business_profile_id": self.state.profiles.get(profile_user),
            "name": name,
            "original_filename": filename,
            "file_type": file_type,
            "is_demo": False,
            "status": "processing",
            "current_version_id": None,
            "created_at": datetime.now(UTC),
        }
        return _Result()

    def insert_version(self, *p: Any) -> _Result:
        vid, did, original, parquet, rows, cols, size, profile = p
        assert did in self.state.datasets
        self.state.versions[vid] = {
            "id": vid,
            "dataset_id": did,
            "version_no": 1,
            "kind": "original",
            "original_path": original,
            "parquet_path": parquet,
            "row_count": rows,
            "column_count": cols,
            "file_size_bytes": size,
            "profile_json": _json(profile),
            "status": "processing",
        }
        return _Result()

    def insert_column(self, *p: Any) -> _Result:
        keys = (
            "dataset_version_id",
            "position",
            "column_name",
            "source_name",
            "inferred_type",
            "suggested_role",
            "role_confidence",
            "null_count",
            "distinct_count",
            "sample_values_json",
        )
        row = dict(zip(keys, p, strict=True))
        assert row["dataset_version_id"] in self.state.versions
        clash = any(
            c["dataset_version_id"] == row["dataset_version_id"]
            and c["column_name"] == row["column_name"]
            for c in self.state.columns
        )
        if clash:
            raise pg_errors.UniqueViolation("dataset_columns unique")
        row["sample_values_json"] = _json(row["sample_values_json"])
        row.update(confirmed_role=None, description=None, unit=None)
        self.state.columns.append(row)
        return _Result()

    def version_ready(self, vid: uuid.UUID, did: uuid.UUID) -> _Result:
        version = self.state.versions[vid]
        assert version["dataset_id"] == did
        version["status"] = "ready"
        return _Result()

    def dataset_ready(self, vid: uuid.UUID, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self.state.datasets.get(did)
        if d is None or d["user_id"] != uid or d["is_demo"]:
            return _Result()
        d.update(current_version_id=vid, status="ready")
        return _Result([(d["created_at"],)])

    def _ref(self, did: uuid.UUID, allowed: Callable[[dict[str, Any]], bool]) -> _Result:
        d = self.state.datasets.get(did)
        if d is None or not allowed(d) or d["status"] != "ready":
            return _Result()
        v = self.state.versions.get(d["current_version_id"])
        if v is None or v["dataset_id"] != did or v["status"] != "ready":
            return _Result()
        return _Result(
            [
                (
                    d["id"],
                    d["name"],
                    d["is_demo"],
                    v["id"],
                    v["version_no"],
                    v["parquet_path"],
                    v["row_count"],
                    copy.deepcopy(v["profile_json"]),
                )
            ]
        )

    def readable(self, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        return self._ref(did, lambda d: d["user_id"] == uid or d["is_demo"])

    def readable_version(self, vid: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self._dataset_of_version(vid)
        v = self.state.versions.get(vid)
        if d is None or v is None or not (d["user_id"] == uid or d["is_demo"]):
            return _Result()
        if d["status"] != "ready" or v["status"] != "ready":
            return _Result()
        row = (d["id"], d["name"], d["is_demo"], v["id"], v["version_no"], v["parquet_path"])
        return _Result([(*row, v["row_count"], copy.deepcopy(v["profile_json"]))])

    # ----- answer_feedback (app/db/repositories/feedback.py) -----

    def _qualifying_run(self, rid: uuid.UUID, uid: uuid.UUID) -> dict[str, Any] | None:
        return next(
            (
                r
                for r in self.state.runs
                if r["id"] == rid
                and r["user_id"] == uid
                and r["conversation_id"] is not None
                and r["dataset_version_id"] is not None
            ),
            None,
        )

    def _answer_of(self, rid: uuid.UUID, uid: uuid.UUID) -> dict[str, Any] | None:
        found = [
            m
            for m in self.state.messages
            if m["analysis_run_id"] == rid and m["user_id"] == uid and m["role"] == "assistant"
        ]
        return max(found, key=lambda m: m["created_at"]) if found else None

    def answered_run(self, rid: uuid.UUID, uid: uuid.UUID) -> _Result:
        r = self._qualifying_run(rid, uid)
        a = self._answer_of(rid, uid) if r is not None else None
        if r is None or a is None:
            return _Result()
        row = (r["tool_name"], copy.deepcopy(r["parameters_json"]), r["dataset_version_id"])
        return _Result([(*row, copy.deepcopy(a["answer_json"]))])

    def lock_run_version(self, rid: uuid.UUID, uid: uuid.UUID) -> _Result:
        r = self._qualifying_run(rid, uid)
        ok = r is not None and r["dataset_version_id"] in self.state.versions
        return _Result([(r["dataset_version_id"],)] if ok and r is not None else [])

    def lock_run_conversation(self, rid: uuid.UUID, uid: uuid.UUID) -> _Result:
        r = self._qualifying_run(rid, uid)
        c = self.state.conversations.get(r["conversation_id"]) if r is not None else None
        return _Result([(c["id"],)] if c is not None and c["user_id"] == uid else [])

    def has_answer(self, rid: uuid.UUID, uid: uuid.UUID) -> _Result:
        ok = self._qualifying_run(rid, uid) is not None and self._answer_of(rid, uid) is not None
        return _Result([(1,)] if ok else [])

    def upsert_feedback(
        self, rating: int, comment: str | None, rid: uuid.UUID, uid: uuid.UUID
    ) -> _Result:
        if not self.has_answer(rid, uid).rows:
            return _Result()
        if uid in self.db.deleted_users:
            raise pg_errors.ForeignKeyViolation("answer_feedback_user_id_fkey")
        assert rating in (-1, 1) and (comment is None or len(comment) <= 500)  # table checks
        self.state.feedback[(rid, uid)] = {"rating": rating, "comment": comment}
        return _Result([(rating, comment)])

    def delete_feedback(self, rid: uuid.UUID, uid: uuid.UUID) -> _Result:
        removed = self.state.feedback.pop((rid, uid), None)
        return _Result(rowcount=0 if removed is None else 1)

    # ----- saved_insights (app/db/repositories/insights.py) -----

    def insert_insight(
        self, title: str, note: str | None, rid: uuid.UUID, uid: uuid.UUID
    ) -> _Result:
        r = self._qualifying_run(rid, uid)
        a = self._answer_of(rid, uid) if r is not None else None
        v = self.state.versions.get(r["dataset_version_id"]) if r is not None else None
        answer = a["answer_json"] if a is not None else None
        if v is None or not isinstance(answer, dict) or answer.get("kind") != "answer":
            return _Result()
        if any(
            i["analysis_run_id"] == rid and i["user_id"] == uid
            for i in self.state.insights.values()
        ):
            return _Result()  # on conflict do nothing
        if uid in self.db.deleted_users:
            raise pg_errors.ForeignKeyViolation("saved_insights_user_id_fkey")
        assert 1 <= len(title) <= 120 and (note is None or len(note) <= 1000)  # table checks
        iid = uuid.uuid4()
        self.state.insights[iid] = {
            "id": iid,
            "user_id": uid,
            "analysis_run_id": rid,
            "dataset_id": v["dataset_id"],
            "answer_json": copy.deepcopy(answer),
            "title": title,
            "note": note,
            "pinned": False,
            "created_at": self._now(),
        }
        return _Result([(iid,)])

    def lock_run_dataset(self, rid: uuid.UUID, uid: uuid.UUID) -> _Result:
        r = self._qualifying_run(rid, uid)
        v = self.state.versions.get(r["dataset_version_id"]) if r is not None else None
        ok = v is not None and v["dataset_id"] in self.state.datasets
        return _Result([(v["dataset_id"],)] if ok and v is not None else [])

    def insight_id_by_run(self, rid: uuid.UUID, uid: uuid.UUID) -> _Result:
        found = [
            i["id"]
            for i in self.state.insights.values()
            if i["analysis_run_id"] == rid and i["user_id"] == uid
        ]
        return _Result([(found[0],)] if found else [])

    def insight_row(self, iid: uuid.UUID, uid: uuid.UUID) -> _Result:
        i = self.state.insights.get(iid)
        if i is None or i["user_id"] != uid:
            return _Result()
        run = next(
            (r for r in self.state.runs if r["id"] == i["analysis_run_id"] and r["user_id"] == uid),
            None,
        )
        conversation = run["conversation_id"] if run is not None else None
        return _Result(
            [
                (
                    i["id"],
                    i["analysis_run_id"],
                    conversation,
                    i["dataset_id"],
                    i["title"],
                    i["note"],
                    i["pinned"],
                    i["created_at"],
                )
            ]
        )

    def update_insight(self, *p: Any) -> _Result:
        set_title, title, set_note, note, set_pinned, pinned, iid, uid = p
        i = self.state.insights.get(iid)
        if i is None or i["user_id"] != uid:
            return _Result()
        if set_title:
            assert title is not None and 1 <= len(title) <= 120
            i["title"] = title
        if set_note:
            assert note is None or len(note) <= 1000
            i["note"] = note
        if set_pinned:
            assert isinstance(pinned, bool)
            i["pinned"] = pinned
        return _Result([(iid,)])

    def delete_insight(self, iid: uuid.UUID, uid: uuid.UUID) -> _Result:
        i = self.state.insights.get(iid)
        if i is None or i["user_id"] != uid:
            return _Result()
        del self.state.insights[iid]
        return _Result([(iid,)])

    def owned(self, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        return self._ref(did, lambda d: d["user_id"] == uid and not d["is_demo"])

    def _dataset_of_version(self, vid: uuid.UUID) -> dict[str, Any] | None:
        v = self.state.versions.get(vid)
        return self.state.datasets.get(v["dataset_id"]) if v else None

    def list_columns(self, vid: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self._dataset_of_version(vid)
        if d is None or not (d["user_id"] == uid or d["is_demo"]):
            return _Result()
        rows = sorted(
            (c for c in self.state.columns if c["dataset_version_id"] == vid),
            key=lambda c: c["position"],
        )
        return _Result(
            [
                (
                    c["position"],
                    c["column_name"],
                    c["source_name"],
                    c["inferred_type"],
                    c["suggested_role"],
                    c["role_confidence"],
                    c["confirmed_role"],
                    c["description"],
                    c["unit"],
                    c.get("is_derived", False),
                    c.get("derivation_json"),
                )
                for c in rows
            ]
        )

    def update_column(self, *p: Any) -> _Result:
        set_role, role, set_desc, desc, set_unit, unit, vid, name, uid = p
        d = self._dataset_of_version(vid)
        if d is None or d["user_id"] != uid or d["is_demo"]:
            return _Result()
        for c in self.state.columns:
            if c["dataset_version_id"] == vid and c["column_name"] == name:
                if set_role:
                    c["confirmed_role"] = role
                if set_desc:
                    c["description"] = desc
                if set_unit:
                    c["unit"] = unit
                return _Result([(uuid.uuid4(),)])
        return _Result()

    def lock_owned(self, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self.state.datasets.get(did)
        if d is None or d["user_id"] != uid or d["is_demo"]:
            return _Result()
        return _Result([(did,)])

    def version_paths(self, did: uuid.UUID) -> _Result:
        return _Result(
            [
                (v["original_path"], v["parquet_path"])
                for v in self.state.versions.values()
                if v["dataset_id"] == did
            ]
        )

    def delete_dataset(self, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self.state.datasets.get(did)
        if d is None or d["user_id"] != uid or d["is_demo"]:
            return _Result()
        del self.state.datasets[did]
        gone = {vid for vid, v in self.state.versions.items() if v["dataset_id"] == did}
        for vid in gone:
            del self.state.versions[vid]
        self.state.columns = [c for c in self.state.columns if c["dataset_version_id"] not in gone]
        # Migration 007: saved_insights.dataset_id cascades.
        self.state.insights = {
            k: i for k, i in self.state.insights.items() if i["dataset_id"] != did
        }
        return _Result([(did,)])

    # ----- prepared versions (create_prepared_version) -----

    def lock_current(self, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self.state.datasets.get(did)
        if d is None or d["user_id"] != uid or d["is_demo"] or d["status"] != "ready":
            return _Result()
        return _Result([(d["current_version_id"],)])

    def next_version_no(self, did: uuid.UUID) -> _Result:
        numbers = [v["version_no"] for v in self.state.versions.values() if v["dataset_id"] == did]
        return _Result([(max(numbers, default=0) + 1,)])

    def insert_prepared_version(self, *p: Any) -> _Result:
        vid, did, number, parent, parquet, rows, cols, size, profile, steps = p
        assert did in self.state.datasets
        assert self.state.versions[parent]["dataset_id"] == did
        if any(
            v["dataset_id"] == did and v["version_no"] == number
            for v in self.state.versions.values()
        ):
            raise pg_errors.UniqueViolation("dataset_versions_dataset_id_version_no_key")
        self.state.versions[vid] = {
            "id": vid,
            "dataset_id": did,
            "version_no": number,
            "parent_version_id": parent,
            "kind": "prepared",
            "original_path": None,
            "parquet_path": parquet,
            "row_count": rows,
            "column_count": cols,
            "file_size_bytes": size,
            "profile_json": _json(profile),
            "prep_steps_json": _json(steps),
            "status": "processing",
        }
        return _Result()

    def insert_prepared_column(self, *p: Any) -> _Result:
        keys = (
            "dataset_version_id",
            "position",
            "column_name",
            "source_name",
            "inferred_type",
            "suggested_role",
            "role_confidence",
            "confirmed_role",
            "description",
            "unit",
            "null_count",
            "distinct_count",
            "sample_values_json",
            "is_derived",
            "derivation_json",
        )
        row = dict(zip(keys, p, strict=True))
        assert row["dataset_version_id"] in self.state.versions
        row["sample_values_json"] = _json(row["sample_values_json"])
        if row["derivation_json"] is not None:
            row["derivation_json"] = _json(row["derivation_json"])
        self.state.columns.append(row)
        return _Result()

    def next_own_version_no(self, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self.state.datasets.get(did)
        numbers = [v["version_no"] for v in self.state.versions.values() if v["dataset_id"] == did]
        if d is None or d["user_id"] != uid or d["is_demo"] or not numbers:
            return _Result([(None,)])
        return _Result([(max(numbers) + 1,)])

    def target_version(self, vid: uuid.UUID, did: uuid.UUID) -> _Result:
        v = self.state.versions.get(vid)
        if v is None or v["dataset_id"] != did or v["status"] != "ready":
            return _Result()
        return _Result([(vid,)])

    def switch_current(self, vid: uuid.UUID, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self.state.datasets.get(did)
        if d is None or d["user_id"] != uid or d["is_demo"]:
            return _Result()
        v = self.state.versions.get(vid)
        if v is None or v["dataset_id"] != did:  # datasets_current_version_fk (migration 004)
            raise pg_errors.ForeignKeyViolation("datasets_current_version_fk")
        d["current_version_id"] = vid
        return _Result([(did,)])

    # ----- business settings and analysis runs -----

    def business_settings(self, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self.state.datasets.get(did)
        if d is None or not (d["user_id"] == uid or d["is_demo"]):
            return _Result()
        row = self.state.business.get(d["user_id"])
        return _Result([(*row, None, None)[:5]] if row else [])

    def insert_run(self, *p: Any) -> _Result:
        conv, uid, tool, params, result, chart, status, tool_ms = p[:8]
        telemetry = p[8:18]
        vid, uid2, conv2, conv3, uid3 = p[18:]
        assert uid == uid2 == uid3 and conv == conv2 == conv3
        d = self._dataset_of_version(vid)
        v = self.state.versions.get(vid)
        if d is None or v is None or v["status"] != "ready":
            return _Result()
        if not (d["user_id"] == uid or d["is_demo"]):
            return _Result()
        if conv is not None:
            c = self.state.conversations.get(conv)
            if c is None or c["user_id"] != uid or c["dataset_id"] != v["dataset_id"]:
                return _Result()
        run_id = uuid.uuid4()
        names = (
            "model",
            "effort",
            "prompt_version",
            "input_tokens",
            "output_tokens",
            "est_cost_usd",
            "llm_ms",
            "validation_retries",
            "grounding_passed",
            "explanation_source",
        )
        self.state.runs.append(
            {
                "id": run_id,
                "conversation_id": conv,
                "user_id": uid,
                "dataset_version_id": vid,
                "tool_name": tool,
                "parameters_json": _json(params),
                "result_json": None if result is None else _json(result),
                "chart_spec_json": None if chart is None else _json(chart),
                "status": status,
                "tool_ms": tool_ms,
                **dict(zip(names, telemetry, strict=True)),
            }
        )
        return _Result([(run_id,)])

    # ----- conversations and messages -----

    def _now(self) -> datetime:
        return self.db.now()

    def insert_conversation(
        self, uid: uuid.UUID, title: str, did: uuid.UUID, uid2: uuid.UUID, guest: bool
    ) -> _Result:
        d = self.state.datasets.get(did)
        if d is None or not (d["user_id"] == uid2 or d["is_demo"]) or d["status"] != "ready":
            return _Result()
        if guest and not d["is_demo"]:
            return _Result()
        if uid in self.db.deleted_users:
            raise pg_errors.ForeignKeyViolation("conversations_user_id_fkey")
        cid = uuid.uuid4()
        now = self._now()
        self.state.conversations[cid] = {
            "id": cid,
            "user_id": uid,
            "dataset_id": did,
            "title": title,
            "created_at": now,
            "updated_at": now,
        }
        return _Result([(cid,)])

    def conversation_info(self, cid: uuid.UUID, uid: uuid.UUID) -> _Result:
        c = self.state.conversations.get(cid)
        if c is None or c["user_id"] != uid:
            return _Result()
        return _Result([(c["title"], c["created_at"])])

    def owned_conversation(self, cid: uuid.UUID, uid: uuid.UUID) -> _Result:
        c = self.state.conversations.get(cid)
        if c is None or c["user_id"] != uid:
            return _Result()
        return _Result([(c["id"], c["dataset_id"])])

    def rename_conversation(self, title: str, cid: uuid.UUID, uid: uuid.UUID, same: str) -> _Result:
        c = self.state.conversations.get(cid)
        if c is None or c["user_id"] != uid or c["title"] == same:
            return _Result()
        c["title"] = title  # migration 006: a title change keeps updated_at
        return _Result([(c["id"], c["dataset_id"], c["title"], c["created_at"])])

    def conversation_row(self, cid: uuid.UUID, uid: uuid.UUID) -> _Result:
        c = self.state.conversations.get(cid)
        if c is None or c["user_id"] != uid:
            return _Result()
        return _Result([(c["id"], c["dataset_id"], c["title"], c["created_at"])])

    def delete_conversation(self, cid: uuid.UUID, uid: uuid.UUID) -> _Result:
        c = self.state.conversations.get(cid)
        if c is None or c["user_id"] != uid:
            return _Result()
        del self.state.conversations[cid]  # messages cascade
        self.state.messages = [m for m in self.state.messages if m["conversation_id"] != cid]
        detached = {r["id"] for r in self.state.runs if r["conversation_id"] == cid}
        self.state.feedback = {  # migration 007: the conversation's ratings are deleted
            k: v for k, v in self.state.feedback.items() if k[0] not in detached
        }
        for i in self.state.insights.values():  # migration 007: insights stay, unlinked
            if i["analysis_run_id"] in detached and i["user_id"] == uid:
                i["analysis_run_id"] = None
        # Migration 007 (TD-047): runs stay as cost records, without the link or the text.
        for r in self.state.runs:
            if r["conversation_id"] == cid and r["user_id"] == uid:
                r.update(
                    conversation_id=None,
                    parameters_json={},
                    result_json=None,
                    chart_spec_json=None,
                )
        return _Result([(cid,)])

    def touch_conversation(self, cid: uuid.UUID, uid: uuid.UUID) -> _Result:
        c = self.state.conversations.get(cid)
        if c is None or c["user_id"] != uid:
            return _Result(rowcount=0)
        c["updated_at"] = self._now()
        return _Result(rowcount=1)

    def runs_today(self, uid: uuid.UUID) -> _Result:
        """daily_rows._RUNS_TODAY_SQL: every fake row is from today."""
        return _Result([(sum(r["user_id"] == uid for r in self.state.runs),)])

    def conversations_today(self, uid: uuid.UUID) -> _Result:
        found = sum(c["user_id"] == uid for c in self.state.conversations.values())
        return _Result([(found,)])

    def lock_questions(self, *_: Any) -> _Result:
        return _Result([("",)])  # every fake checkout is already serialised

    def find_question(
        self, lease_s: float, cid: uuid.UUID, cmid: uuid.UUID, uid: uuid.UUID
    ) -> _Result:
        for m in self.state.messages:
            if (
                m["conversation_id"] == cid
                and m["client_message_id"] == cmid
                and m["user_id"] == uid
                and m["role"] == "user"
            ):
                abandoned = (self._now() - m["created_at"]).total_seconds() > lease_s
                return _Result(
                    [
                        (
                            m["id"],
                            m["status"],
                            m["content"],
                            m["created_at"],
                            m["analysis_run_id"],
                            abandoned,
                        )
                    ]
                )
        return _Result()

    def insert_question(
        self, content: str, cmid: uuid.UUID, cid: uuid.UUID, uid: uuid.UUID
    ) -> _Result:
        c = self.state.conversations.get(cid)
        if c is None or c["user_id"] != uid:
            return _Result()
        if any(
            m["conversation_id"] == cid and m["client_message_id"] == cmid
            for m in self.state.messages
        ):
            return _Result()
        mid = uuid.uuid4()
        now = self._now()
        self.state.messages.append(
            {
                "id": mid,
                "conversation_id": cid,
                "user_id": uid,
                "role": "user",
                "content": content,
                "analysis_run_id": None,
                "answer_json": None,
                "status": "pending",
                "client_message_id": cmid,
                "created_at": now,
            }
        )
        return _Result([(mid, now)])

    def claim_question(  # noqa: PLR0913 - the statement's named parameters
        self,
        *,
        reclaim: uuid.UUID | None,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        cmid: uuid.UUID,
        content: str,
        user_cap: int,
        global_cap: int,
        guest_cap: int | None,
    ) -> _Result:
        """_CLAIM_QUESTION_SQL: the caps, then the insert or re-run and its count (one day).
        A guest_cap marks the claiming user as a guest (auth.users.is_anonymous)."""
        if guest_cap is not None:
            self.state.guests.add(user_id)
        user_full = self.state.usage.get(user_id, (0, 0))[0] >= user_cap
        # The greater of the stored total and the live sum (the safety net, TD-105).
        live = sum(q for q, _ in self.state.usage.values())
        global_full = max(self.state.total_questions, live) >= global_cap
        if guest_cap is not None:
            live_guests = sum(q for u, (q, _) in self.state.usage.items() if u in self.state.guests)
            guest_total = max(self.state.total_guest_questions, live_guests)
            global_full = global_full or guest_total >= guest_cap
        if user_full or global_full:
            return _Result([(user_full, global_full, None, None, 0)])
        if reclaim is None:
            row = self.insert_question(content, cmid, conversation_id, user_id).fetchone()
        else:
            again = self.reclaim_question(reclaim, user_id).fetchone()
            row = None if again is None else (reclaim, again[0])
        if row is None:
            return _Result([(False, False, None, None, 0)])
        self.usage_increment(user_id, None, 1, 0)  # raises for a removed user
        return _Result([(False, False, row[0], row[1], 1)])

    def _message(self, mid: uuid.UUID, uid: uuid.UUID) -> dict[str, Any] | None:
        return next(
            (m for m in self.state.messages if m["id"] == mid and m["user_id"] == uid), None
        )

    def reclaim_question(self, mid: uuid.UUID, uid: uuid.UUID) -> _Result:
        m = self._message(mid, uid)
        if m is None or m["role"] != "user" or m["status"] == "complete":
            return _Result()
        m["status"] = "pending"
        m["created_at"] = self._now()
        return _Result([(m["created_at"],)])

    def saved_answer(self, rid: uuid.UUID, uid: uuid.UUID) -> _Result:
        found = [
            m
            for m in self.state.messages
            if m["analysis_run_id"] == rid and m["user_id"] == uid and m["role"] == "assistant"
        ]
        found.sort(key=lambda m: m["created_at"], reverse=True)
        return _Result([(m["id"], copy.deepcopy(m["answer_json"])) for m in found[:1]])

    def complete_question(
        self, rid: uuid.UUID, mid: uuid.UUID, uid: uuid.UUID, claimed: datetime
    ) -> _Result:
        m = self._message(mid, uid)
        if m is None or m["status"] != "pending" or m["created_at"] != claimed:
            return _Result(rowcount=0)
        assert any(r["id"] == rid and r["user_id"] == uid for r in self.state.runs)
        m.update(status="complete", analysis_run_id=rid)
        return _Result(rowcount=1)

    def fail_question(self, mid: uuid.UUID, uid: uuid.UUID, claimed: datetime) -> _Result:
        m = self._message(mid, uid)
        if m is None or m["status"] != "pending" or m["created_at"] != claimed:
            return _Result(rowcount=0)
        m["status"] = "failed"
        return _Result(rowcount=1)

    def insert_answer(self, *p: Any) -> _Result:
        aid, content, rid, answer, claimed, cid, uid = p
        c = self.state.conversations.get(cid)
        if c is None or c["user_id"] != uid:
            return _Result()
        created = max(self._now(), claimed + timedelta(microseconds=1))
        self.state.messages.append(
            {
                "id": aid,
                "conversation_id": cid,
                "user_id": uid,
                "role": "assistant",
                "content": content,
                "analysis_run_id": rid,
                "answer_json": _json(answer),
                "status": "complete",
                "client_message_id": None,
                "created_at": created,
            }
        )
        return _Result([(aid,)])

    def recent_turns(self, cid: uuid.UUID, uid: uuid.UUID, limit: int) -> _Result:
        rows = [
            m
            for m in self.state.messages
            if m["conversation_id"] == cid
            and m["user_id"] == uid
            and m["status"] == "complete"
            and m["analysis_run_id"] is not None
        ]
        rows.sort(key=lambda m: (m["created_at"], m["role"]), reverse=True)
        return _Result(
            [(m["role"], m["content"], copy.deepcopy(m["answer_json"])) for m in rows[:limit]]
        )

    def daily_totals(self, _day: Any) -> _Result:
        return _Result([(self.state.total_questions, self.state.total_guest_questions)])

    def business_profile(self, did: uuid.UUID, uid: uuid.UUID) -> _Result:
        d = self.state.datasets.get(did)
        if d is None or not (d["user_id"] == uid or d["is_demo"]):
            return _Result()
        row = self.state.profile_text.get(d["user_id"])
        return _Result([row] if row else [])


class FakeDatasetDb:
    """Stands in for psycopg_pool.ConnectionPool (its constructor and checkouts)."""

    handlers: dict[str, Callable[..., _Result]] = {
        usage_repo._INCREMENT_SQL: FakeDatasetConnection.usage_increment,
        usage_repo._REFUND_QUESTION_SQL: FakeDatasetConnection.usage_refund,
        usage_repo._RESERVE_UPLOAD_SQL: FakeDatasetConnection.usage_reserve_upload,
        usage_repo._REFUND_UPLOAD_SQL: FakeDatasetConnection.usage_refund_upload,
        USAGE_SELECT_SQL: FakeDatasetConnection.usage_select,
        repo._INSERT_DATASET_SQL: FakeDatasetConnection.insert_dataset,
        repo._INSERT_VERSION_SQL: FakeDatasetConnection.insert_version,
        repo._INSERT_COLUMN_SQL: FakeDatasetConnection.insert_column,
        repo._VERSION_READY_SQL: FakeDatasetConnection.version_ready,
        repo._DATASET_READY_SQL: FakeDatasetConnection.dataset_ready,
        repo._READABLE_SQL: FakeDatasetConnection.readable,
        repo._READABLE_VERSION_SQL: FakeDatasetConnection.readable_version,
        feedback_repo._ANSWERED_RUN_SQL: FakeDatasetConnection.answered_run,
        feedback_repo._LOCK_VERSION_SQL: FakeDatasetConnection.lock_run_version,
        feedback_repo._LOCK_CONVERSATION_SQL: FakeDatasetConnection.lock_run_conversation,
        feedback_repo._UPSERT_SQL: FakeDatasetConnection.upsert_feedback,
        feedback_repo._HAS_ANSWER_SQL: FakeDatasetConnection.has_answer,
        feedback_repo._DELETE_SQL: FakeDatasetConnection.delete_feedback,
        insights_repo._LOCK_DATASET_SQL: FakeDatasetConnection.lock_run_dataset,
        insights_repo._INSERT_SQL: FakeDatasetConnection.insert_insight,
        insights_repo._ID_BY_RUN_SQL: FakeDatasetConnection.insight_id_by_run,
        insights_repo._ROW_SQL: FakeDatasetConnection.insight_row,
        insights_repo._UPDATE_SQL: FakeDatasetConnection.update_insight,
        insights_repo._DELETE_SQL: FakeDatasetConnection.delete_insight,
        repo._OWNED_SQL: FakeDatasetConnection.owned,
        repo._COLUMNS_SQL: FakeDatasetConnection.list_columns,
        repo._UPDATE_COLUMN_SQL: FakeDatasetConnection.update_column,
        repo._LOCK_OWNED_SQL: FakeDatasetConnection.lock_owned,
        repo._VERSION_PATHS_SQL: FakeDatasetConnection.version_paths,
        repo._DELETE_DATASET_SQL: FakeDatasetConnection.delete_dataset,
        repo._LOCK_CURRENT_SQL: FakeDatasetConnection.lock_current,
        repo._NEXT_VERSION_NO_SQL: FakeDatasetConnection.next_version_no,
        repo._INSERT_PREPARED_VERSION_SQL: FakeDatasetConnection.insert_prepared_version,
        repo._INSERT_PREPARED_COLUMN_SQL: FakeDatasetConnection.insert_prepared_column,
        repo._NEXT_OWN_VERSION_NO_SQL: FakeDatasetConnection.next_own_version_no,
        repo._TARGET_VERSION_SQL: FakeDatasetConnection.target_version,
        repo._SWITCH_CURRENT_SQL: FakeDatasetConnection.switch_current,
        profiles_repo._SETTINGS_SQL: FakeDatasetConnection.business_settings,
        runs_repo._INSERT_RUN_SQL: FakeDatasetConnection.insert_run,
        conversations_repo._INSERT_CONVERSATION_SQL: FakeDatasetConnection.insert_conversation,
        conversations_repo._CREATED_SQL: FakeDatasetConnection.conversation_info,
        conversations_repo._OWNED_CONVERSATION_SQL: FakeDatasetConnection.owned_conversation,
        conversations_repo._TOUCH_SQL: FakeDatasetConnection.touch_conversation,
        conversations_repo._LOCK_OWNED_CONVERSATION_SQL: FakeDatasetConnection.owned_conversation,
        conversations_repo._RENAME_SQL: FakeDatasetConnection.rename_conversation,
        conversations_repo._ROW_SQL: FakeDatasetConnection.conversation_row,
        conversations_repo._DELETE_SQL: FakeDatasetConnection.delete_conversation,
        messages_repo.LOCK_TIMEOUT_SQL: FakeDatasetConnection.lock_questions,
        messages_repo.LOCK_USER_SQL: FakeDatasetConnection.lock_questions,
        messages_repo.LOCK_GLOBAL_SQL: FakeDatasetConnection.lock_questions,
        messages_repo._FIND_QUESTION_SQL: FakeDatasetConnection.find_question,
        messages_repo._FIND_QUESTION_LOCKED_SQL: FakeDatasetConnection.find_question,
        messages_repo._INSERT_QUESTION_SQL: FakeDatasetConnection.insert_question,
        messages_repo._RECLAIM_QUESTION_SQL: FakeDatasetConnection.reclaim_question,
        messages_repo._CLAIM_QUESTION_SQL: FakeDatasetConnection.claim_question,
        messages_repo._SAVED_ANSWER_SQL: FakeDatasetConnection.saved_answer,
        messages_repo._COMPLETE_QUESTION_SQL: FakeDatasetConnection.complete_question,
        messages_repo._FAIL_QUESTION_SQL: FakeDatasetConnection.fail_question,
        messages_repo._INSERT_ANSWER_SQL: FakeDatasetConnection.insert_answer,
        messages_repo._RECENT_TURNS_SQL: FakeDatasetConnection.recent_turns,
        usage_repo._DAILY_TOTALS_SQL: FakeDatasetConnection.daily_totals,
        daily_rows.LOCK_ROWS_SQL: FakeDatasetConnection.lock_questions,
        daily_rows._RUNS_TODAY_SQL: FakeDatasetConnection.runs_today,
        daily_rows._CONVERSATIONS_TODAY_SQL: FakeDatasetConnection.conversations_today,
        profiles_repo._PROFILE_SQL: FakeDatasetConnection.business_profile,
    }

    def __init__(self) -> None:
        self.state = DbState()
        self.statements: list[str] = []
        self.fail_on: dict[str, Callable[[], Exception]] = {}
        self.before: dict[str, Callable[[DbState], None]] = {}
        self.deleted_users: set[uuid.UUID] = set()
        self.refund_days: list[Any] = []  # the usage_date of every refund statement
        self.upload_days: list[Any] = []  # the usage_date of every upload reservation
        self.checkouts = 0
        # Every checkout is one serialisable transaction (threads take turns), so tests of
        # simultaneous requests see what the advisory lock gives the real database.
        self._tx = threading.RLock()
        self.clock_offset = timedelta(0)  # tests move the database clock forward
        self.lose_commit_ack = False  # the next commit lands but raises
        self.fail_commit = False  # the next commit raises and does not land

    def now(self) -> datetime:
        # Strictly increasing, like clock_timestamp() between statements.
        stamp = datetime.now(UTC) + self.clock_offset
        last = getattr(self, "_last_now", None)
        if last is not None and stamp <= last:
            stamp = last + timedelta(microseconds=1)
        self._last_now = stamp
        return stamp

    def __call__(self, *_: Any, **__: Any) -> FakeDatasetDb:  # the pool constructor
        return self

    def open(self, wait: bool = True) -> None:
        pass

    def close(self, timeout: float = 0) -> None:
        pass

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[FakeDatasetConnection]:
        with self._tx:
            self.checkouts += 1
            snapshot = copy.deepcopy(self.state)
            try:
                yield FakeDatasetConnection(self)
            except BaseException:
                self.state = snapshot  # rollback
                raise
            if self.lose_commit_ack:  # committed, but the acknowledgement never arrives
                self.lose_commit_ack = False
                raise psycopg.OperationalError("connection lost during commit")
            if self.fail_commit:  # the commit never lands
                self.fail_commit = False
                self.state = snapshot
                raise psycopg.OperationalError("connection lost before commit")

    def fail_with_operational_error(self, query: str) -> None:
        self.fail_on[query] = lambda: psycopg.OperationalError("connection lost")

    # ----- helpers for tests -----

    def mark_demo(self, dataset_id: uuid.UUID) -> None:
        self.state.datasets[dataset_id]["is_demo"] = True

    def dataset_count(self) -> int:
        return len(self.state.datasets)
