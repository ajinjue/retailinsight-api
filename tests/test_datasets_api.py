"""Dataset routes through TestClient: upload, preview, profile, column roles and delete.

Only external services are faked: Supabase Storage (tests/fakes.py FakeStorage through
httpx.MockTransport) and PostgreSQL (FakeDatasetDb at the pool level). Every rejected or failed
upload is checked to leave no file and no dataset row behind.
"""

from __future__ import annotations

import io
import json
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

import psycopg
import pytest
from fastapi.testclient import TestClient

import app.db.pool
import app.ingestion.pipeline as pipeline
from app.api.datasets import MAX_COLUMNS_BODY
from app.db.repositories import datasets as repo
from app.db.repositories import usage as usage_repo
from app.schemas.datasets import MAX_COLUMN_UPDATES, ColumnRole
from app.storage import StorageClient
from tests.conftest import FakeJwksEndpoint, TokenFactory, assert_error_shape, make_settings
from tests.fakes import FakeDatasetDb, FakeStorage

FIXTURES = Path(__file__).parent / "fixtures"
UPLOADS = FIXTURES / "uploads"
CLEAN_CSV = (UPLOADS / "clean_crlf.csv").read_bytes()
XLSX = (UPLOADS / "clean_openpyxl.xlsx").read_bytes()
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _reject_constant(name: str) -> None:
    raise ValueError(f"non-JSON constant {name}")


def strict_json(text: str) -> Any:
    """Parse a body, failing on NaN or Infinity (which json.dumps would otherwise allow)."""
    return json.loads(text, parse_constant=_reject_constant)


@dataclass
class Api:
    client: TestClient
    storage: FakeStorage
    db: FakeDatasetDb
    make_token: TokenFactory
    owner: uuid.UUID
    stranger: uuid.UUID

    def auth(self, user: uuid.UUID | None = None, *, guest: bool = False) -> dict[str, str]:
        sub = str(user or uuid.uuid4())
        return {"Authorization": f"Bearer {self.make_token(sub=sub, is_anonymous=guest)}"}

    def upload(
        self,
        content: bytes = CLEAN_CSV,
        filename: str = "sales.csv",
        user: uuid.UUID | None = None,
        *,
        guest: bool = False,
        content_type: str = "text/csv",
    ) -> Any:
        return self.client.post(
            "/api/datasets",
            files={"file": (filename, content, content_type)},
            headers=self.auth(user or self.owner, guest=guest),
        )

    def uploaded(self, content: bytes = CLEAN_CSV, filename: str = "sales.csv") -> uuid.UUID:
        response = self.upload(content, filename)
        assert response.status_code == 201, response.text
        return uuid.UUID(response.json()["dataset_id"])


ApiFactory = Callable[..., Api]


@pytest.fixture
def build_api(
    monkeypatch: pytest.MonkeyPatch, jwks_endpoint: FakeJwksEndpoint, make_token: TokenFactory
) -> Iterator[ApiFactory]:
    clients: list[TestClient] = []

    def _build(**overrides: Any) -> Api:
        from app.factory import create_app

        db = FakeDatasetDb()
        monkeypatch.setattr(app.db.pool, "ConnectionPool", db)
        settings = make_settings(**overrides)
        application = create_app(settings)
        storage = FakeStorage()
        application.state.storage = StorageClient(settings, transport=storage.transport())
        client = TestClient(application, raise_server_exceptions=False)
        client.__enter__()
        clients.append(client)
        return Api(client, storage, db, make_token, uuid.uuid4(), uuid.uuid4())

    yield _build
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def api(build_api: ApiFactory) -> Api:
    return build_api()


def assert_nothing_stored(api: Api) -> None:
    assert api.storage.objects == {}
    assert api.db.dataset_count() == 0
    assert api.db.state.versions == {}
    assert api.db.state.columns == []


# ----- upload: happy paths -----


def test_upload_csv_stores_files_and_registers_ready_dataset(api: Api) -> None:
    response = api.upload()
    assert response.status_code == 201, response.text
    body = strict_json(response.text)
    dataset_id = uuid.UUID(body["dataset_id"])
    version_id = uuid.UUID(body["version_id"])
    assert body["status"] == "ready"
    assert body["name"] == "sales"
    assert body["original_filename"] == "sales.csv"
    assert body["file_type"] == "csv"
    assert body["profile"]["row_count"] == 1000
    assert body["profile"]["column_count"] == 13
    assert [c["column_name"] for c in body["columns"]][:2] == ["transaction_id", "transaction_date"]

    prefix = f"datasets/{api.owner}/{dataset_id}/"
    assert set(api.storage.objects) == {prefix + "original.csv", prefix + "v1.parquet"}
    assert api.storage.objects[prefix + "original.csv"] == CLEAN_CSV

    dataset = api.db.state.datasets[dataset_id]
    assert dataset["user_id"] == api.owner
    assert dataset["status"] == "ready"
    assert dataset["is_demo"] is False
    assert dataset["current_version_id"] == version_id
    version = api.db.state.versions[version_id]
    assert (version["version_no"], version["kind"], version["status"]) == (1, "original", "ready")
    assert version["row_count"] == 1000
    assert version["file_size_bytes"] == len(CLEAN_CSV)
    assert len(api.db.state.columns) == 13
    assert api.db.state.usage[api.owner] == (0, 1)


def test_upload_writes_rows_in_one_transaction(api: Api) -> None:
    api.uploaded()
    inserts = [
        repo._INSERT_DATASET_SQL,
        repo._INSERT_VERSION_SQL,
        repo._INSERT_COLUMN_SQL,
        repo._VERSION_READY_SQL,
        repo._DATASET_READY_SQL,
    ]
    # The usage reservation and the registration; the response is not re-read (TD-027).
    assert api.db.checkouts == 2
    statements = [s for s in api.db.statements if s in inserts]
    assert statements[0] == repo._INSERT_DATASET_SQL
    assert statements[-1] == repo._DATASET_READY_SQL


@pytest.mark.parametrize(
    ("fixture", "extension", "file_type"),
    [
        ("clean_openpyxl.xlsx", "xlsx", "xlsx"),
        ("clean_tab.tsv", "tsv", "csv"),
        ("clean_semicolon_eu.csv", "csv", "csv"),
    ],
)
def test_upload_other_formats(api: Api, fixture: str, extension: str, file_type: str) -> None:
    response = api.upload((UPLOADS / fixture).read_bytes(), f"My File.{extension.upper()}")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["file_type"] == file_type
    assert body["profile"]["row_count"] == 1000
    key = f"datasets/{api.owner}/{body['dataset_id']}/original.{extension}"
    assert key in api.storage.objects


def test_storage_key_extension_and_names_come_from_safe_values(api: Api) -> None:
    response = api.upload(CLEAN_CSV, "..\\..\\evil/name.CSV")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["original_filename"] == "name.CSV"
    assert body["name"] == "name"
    keys = sorted(api.storage.objects)
    assert keys == [
        f"datasets/{api.owner}/{body['dataset_id']}/original.csv",
        f"datasets/{api.owner}/{body['dataset_id']}/v1.parquet",
    ]


def test_blank_and_duplicate_headers_are_renamed_and_kept(api: Api) -> None:
    content = (FIXTURES / "edge" / "headers_blank_duplicate_emoji.csv").read_bytes()
    response = api.upload(content, "headers.csv")
    assert response.status_code == 201, response.text
    body = response.json()
    columns = {c["column_name"]: c["source_name"] for c in body["columns"]}
    assert columns == {
        "column_1": "",
        "sales_amount": "sales_amount",
        "sales_amount_2": "sales_amount",
        "📦 product": "📦 product",
        "column_5": " ",
        "Unnamed: 5": "Unnamed: 5",
        "category": "category",
    }
    renamed = [w for w in body["profile"]["warnings"] if w["code"] == "renamed_columns"]
    assert {w["column"] for w in renamed} == {"column_1", "sales_amount_2", "column_5"}
    stored = {c["column_name"]: c["source_name"] for c in api.db.state.columns}
    assert stored == columns


def test_nan_and_infinite_values_are_null_in_every_response(api: Api) -> None:
    content = (FIXTURES / "edge" / "nan_infinite.csv").read_bytes()
    upload = api.upload(content, "nan.csv")
    assert upload.status_code == 201, upload.text
    dataset_id = upload.json()["dataset_id"]
    headers = api.auth(api.owner)
    profile = api.client.get(f"/api/datasets/{dataset_id}/profile", headers=headers)
    preview = api.client.get(f"/api/datasets/{dataset_id}/preview", headers=headers)
    for response in (upload, profile, preview):
        assert response.status_code in (200, 201)
        strict_json(response.text)
        assert "NaN" not in response.text
        assert "Infinity" not in response.text
    rows = preview.json()["rows"]
    sales = [row[1] for row in rows]
    assert sales == [10.0, None, None, None, None, None, 12.5, 7.25]
    quantity = [row[2] for row in rows]
    assert quantity == [1, 2, 3, 1, 2, 1, None, 1]
    columns = {c["name"]: c for c in profile.json()["profile"]["columns"]}
    assert columns["sales_amount"]["null_count"] == 5
    codes = {(w["code"], w["column"]) for w in profile.json()["profile"]["warnings"]}
    assert ("non_finite_values", "sales_amount") in codes


# ----- upload: refused -----


def test_guest_upload_is_refused_before_counting(api: Api) -> None:
    response = api.upload(guest=True)
    assert_error_shape(response, 403, "guest_not_allowed")
    assert_nothing_stored(api)
    assert api.db.state.usage == {}


def test_daily_upload_cap(api: Api) -> None:
    api.db.state.usage[api.owner] = (0, 10)
    response = api.upload()
    assert_error_shape(response, 429, "daily_limit")
    assert_nothing_stored(api)
    # TD-022: the refused upload is not counted, so /api/me never shows more than the limit.
    assert api.db.state.usage[api.owner] == (0, 10)
    me = api.client.get("/api/me", headers=api.auth(api.owner)).json()["usage"]
    assert (me["uploads_used"], me["uploads_limit"]) == (10, 10)


def test_the_last_place_of_the_day_is_taken_once(api: Api) -> None:
    api.db.state.usage[api.owner] = (0, 9)
    assert api.upload().status_code == 201
    assert_error_shape(api.upload(), 429, "daily_limit")
    assert api.db.state.usage[api.owner] == (0, 10)


def test_a_zero_upload_limit_counts_nothing(build_api: ApiFactory) -> None:
    api = build_api(daily_uploads=0)
    assert_error_shape(api.upload(), 429, "daily_limit")
    assert api.db.state.usage == {}


def test_purged_user_gets_401(api: Api) -> None:
    api.db.deleted_users.add(api.owner)
    assert_error_shape(api.upload(), 401, "unauthorized")
    assert_nothing_stored(api)


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _zip_bomb() -> bytes:
    """An xlsx-like zip whose sheet expands to 101 MB of zeros (about 100 KB compressed)."""
    buffer = io.BytesIO()
    chunk = b"\x00" * (1024 * 1024)
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", b"<Types/>")
        archive.writestr("xl/workbook.xml", b"<workbook/>")
        with archive.open("xl/worksheets/sheet1.xml", "w", force_zip64=True) as member:
            for _ in range(101):
                member.write(chunk)
    return buffer.getvalue()


MACRO_TYPES = (
    b'<Types><Override ContentType="application/vnd.ms-excel.sheet.macroEnabled.main+xml"/></Types>'
)

REJECTED = {
    "empty": ("empty.csv", b"", 400, "invalid_file"),
    "header_only": ("h.csv", b"a,b,c\r\n", 400, "invalid_file"),
    "whitespace_only": ("w.csv", b"  \r\n\r\n", 400, "invalid_file"),
    "wrong_extension_txt": ("data.txt", CLEAN_CSV, 400, "invalid_file"),
    "wrong_extension_exe": ("data.exe", b"MZ\x90\x00", 400, "invalid_file"),
    "no_extension": ("data", CLEAN_CSV, 400, "invalid_file"),
    "renamed_exe_as_csv": (
        "data.csv",
        b"MZ\x90\x00\x03\x00\x00\x00" + bytes(200),
        400,
        "invalid_file",
    ),
    "png_as_xlsx": ("data.xlsx", b"\x89PNG\r\n\x1a\n" + bytes(100), 400, "invalid_file"),
    "zip_as_csv": ("data.csv", _zip({"a.txt": b"hello"}), 400, "invalid_file"),
    "xlsm_extension": ("book.xlsm", XLSX, 400, "invalid_file"),
    "xls_extension": ("book.xls", b"\xd0\xcf\x11\xe0" + bytes(100), 400, "invalid_file"),
    "macro_zip_named_xlsx": (
        "book.xlsx",
        _zip(
            {
                "[Content_Types].xml": MACRO_TYPES,
                "xl/workbook.xml": b"<workbook/>",
                "xl/vbaProject.bin": b"\x00" * 10,
            }
        ),
        400,
        "invalid_file",
    ),
    "zip_bomb": ("bomb.xlsx", _zip_bomb(), 400, "invalid_file"),
    "zip_not_workbook": ("book.xlsx", _zip({"hello.txt": b"hi"}), 400, "invalid_file"),
    "corrupted_workbook": (
        "book.xlsx",
        _zip({"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"not xml <<<"}),
        400,
        "invalid_file",
    ),
    "ragged_csv": ("r.csv", b"a,b\n1,2\n3,4,5\n", 400, "invalid_file"),
}


@pytest.mark.parametrize("case", sorted(REJECTED))
def test_rejected_files_store_nothing(api: Api, case: str) -> None:
    filename, content, status, code = REJECTED[case]
    response = api.upload(content, filename, content_type="application/octet-stream")
    error = assert_error_shape(response, status, code)
    assert "Traceback" not in error["message"]
    assert_nothing_stored(api)
    assert api.storage.calls == []


def test_macro_and_bomb_messages_are_specific(api: Api) -> None:
    macro = api.upload(REJECTED["macro_zip_named_xlsx"][1], "book.xlsx")
    assert "Macro-enabled" in macro.json()["error"]["message"]
    bomb = api.upload(REJECTED["zip_bomb"][1], "bomb.xlsx")
    assert "100 MB" in bomb.json()["error"]["message"]


def test_ragged_row_names_the_line(api: Api) -> None:
    response = api.upload(b"a,b\n1,2\n3,4,5\n", "r.csv")
    assert response.json()["error"]["message"] == "Line 3 has more values than the header row."


def test_csv_over_its_size_limit(build_api: ApiFactory) -> None:
    api = build_api(max_csv_mb=1)
    rows = b"".join(b"TX%07d,2025-06-01,P1,Mug,Home,1,1.00\n" % i for i in range(30_000))
    content = b"id,date,pid,name,cat,qty,price\n" + rows
    assert len(content) > 1024 * 1024
    response = api.upload(content, "big.csv")
    error = assert_error_shape(response, 413, "file_too_large")
    assert "1 MB" in error["message"]
    assert_nothing_stored(api)
    assert api.db.state.usage[api.owner] == (0, 0)  # given back (TD-022)
    assert api.db.refund_days == api.db.upload_days  # on the day it was counted


def test_body_over_the_request_limit_is_refused_before_the_endpoint(build_api: ApiFactory) -> None:
    api = build_api(max_csv_mb=1, max_xlsx_mb=1)  # request limit: 1 MB + 1 MB overhead
    response = api.upload(b"a,b\n" + b"1,2\n" * 700_000, "huge.csv")
    assert_error_shape(response, 413, "file_too_large")
    assert_nothing_stored(api)
    assert api.db.state.usage == {}  # refused before the upload was counted


def test_chunked_body_over_the_limit_is_cut_off(build_api: ApiFactory) -> None:
    api = build_api(max_csv_mb=1, max_xlsx_mb=1)
    boundary = "xyz"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.csv"\r\n'
        "Content-Type: text/csv\r\n\r\n"
    ).encode()

    def body() -> Iterator[bytes]:
        yield head
        for _ in range(3):
            yield b"1,2\n" * 250_000  # 1 MB per chunk, no Content-Length

    response = api.client.post(
        "/api/datasets",
        content=body(),
        headers={
            **api.auth(api.owner),
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
    )
    assert_error_shape(response, 413, "file_too_large")
    assert_nothing_stored(api)


def test_too_many_rows(build_api: ApiFactory) -> None:
    api = build_api(max_rows=10)
    error = assert_error_shape(api.upload(), 413, "file_too_large")
    assert "10 rows" in error["message"]
    assert_nothing_stored(api)
    # Found by a full parse, so it counts (security review M1): not given back.
    assert api.db.state.usage[api.owner] == (0, 1)
    assert api.db.refund_days == []


def test_repeated_row_limit_refusals_reach_the_daily_cap(build_api: ApiFactory) -> None:
    api = build_api(max_rows=10, daily_uploads=3)
    for _ in range(3):
        assert_error_shape(api.upload(), 413, "file_too_large")
    assert_error_shape(api.upload(), 429, "daily_limit")
    assert api.db.state.usage[api.owner] == (0, 3)


def test_an_unexpected_parse_error_counts(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(pipeline, "profile_table", broken)
    assert api.upload().status_code == 500
    assert api.db.state.usage[api.owner] == (0, 1)


def test_a_file_the_user_must_fix_still_counts(api: Api) -> None:
    # Owner decision (2026-12-05): a 400 counts; only size limits and failures are given back.
    assert_error_shape(api.upload(b"a,b\n1,2\n3,4,5\n", "r.csv"), 400, "invalid_file")
    assert api.db.state.usage[api.owner] == (0, 1)
    assert api.db.refund_days == []


def test_a_failed_refund_is_logged_and_the_413_still_returned(
    build_api: ApiFactory, caplog: pytest.LogCaptureFixture
) -> None:
    api = build_api(max_csv_mb=1)
    api.db.fail_with_operational_error(usage_repo._REFUND_UPLOAD_SQL)
    big = b"a,b\n" + b"1,2\n" * 300_000
    error = assert_error_shape(api.upload(big, "big.csv"), 413, "file_too_large")
    assert "1 MB" in error["message"]
    assert api.db.state.usage[api.owner] == (0, 1)
    assert any(
        "could not give back an upload after FileTooLargeError" in r.getMessage()
        for r in caplog.records
    )


def test_too_many_columns(build_api: ApiFactory) -> None:
    api = build_api(max_columns=5)
    error = assert_error_shape(api.upload(), 400, "invalid_file")
    assert "13 columns" in error["message"]
    assert_nothing_stored(api)


@pytest.mark.parametrize("fixture", ["clean_crlf.csv", "clean_openpyxl.xlsx"])
def test_too_many_cells(build_api: ApiFactory, fixture: str) -> None:
    api = build_api(max_cells=1300)  # 13 columns: at most 100 rows
    error = assert_error_shape(
        api.upload((UPLOADS / fixture).read_bytes(), fixture), 400, "invalid_file"
    )
    assert "too many cells" in error["message"]
    assert_nothing_stored(api)


def test_second_concurrent_upload_gets_503_with_retry_after(build_api: ApiFactory) -> None:
    api = build_api(parse_wait_s=0.05)  # PARSE_RETRY_AFTER_S keeps its default, 10
    assert pipeline._parse_slot.acquire(timeout=1)  # another upload is being parsed
    try:
        response = api.upload()
    finally:
        pipeline._parse_slot.release()
    error = assert_error_shape(response, 503, "service_unavailable")
    assert error["retry_after"] == 10
    assert response.headers["Retry-After"] == "10"
    assert_nothing_stored(api)
    assert api.db.state.usage[api.owner] == (0, 0)  # a service failure is given back


def test_parse_wait_and_retry_after_come_from_settings(build_api: ApiFactory) -> None:
    """PARSE_WAIT_S bounds the wait for the parse slot; PARSE_RETRY_AFTER_S is the hint."""
    api = build_api(parse_wait_s=0.2, parse_retry_after_s=7)
    assert pipeline._parse_slot.acquire(timeout=1)
    try:
        started = time.monotonic()
        response = api.upload()
        waited = time.monotonic() - started
    finally:
        pipeline._parse_slot.release()
    error = assert_error_shape(response, 503, "service_unavailable")
    assert error["retry_after"] == 7
    assert response.headers["Retry-After"] == "7"
    assert 0.2 <= waited < 5


def test_parse_slot_is_released_after_a_failed_parse(api: Api) -> None:
    assert api.upload(b"a,b\n1,2\n3,4,5\n", "r.csv").status_code == 400
    assert pipeline._parse_slot.acquire(timeout=0.01)
    pipeline._parse_slot.release()


def test_uploads_are_parsed_one_at_a_time(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    active, peak = 0, 0
    lock = threading.Lock()
    real = pipeline.profile_table

    def tracking(table: Any) -> Any:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            return real(table)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(pipeline, "profile_table", tracking)
    threads = [threading.Thread(target=api.upload) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert peak == 1
    assert api.db.dataset_count() == 3


# ----- upload: failures after validation leave nothing behind -----


def test_storage_error_on_second_file_removes_the_first(api: Api) -> None:
    api.storage.fail_upload_on = 2
    assert_error_shape(api.upload(), 503, "service_unavailable")
    assert_nothing_stored(api)
    assert api.db.state.usage[api.owner] == (0, 0)  # given back (TD-022)
    deletes = [key for method, key in api.storage.calls if method == "DELETE"]
    assert deletes == [""]  # one bulk delete call with both keys


def test_storage_timeout_removes_a_file_that_landed_anyway(api: Api) -> None:
    api.storage.timeout_upload_on = 1
    api.storage.store_before_timeout = True
    assert_error_shape(api.upload(), 503, "service_unavailable")
    assert_nothing_stored(api)


def test_database_failure_at_registration_removes_files_and_rows(api: Api) -> None:
    api.db.fail_with_operational_error(repo._INSERT_COLUMN_SQL)
    assert_error_shape(api.upload(), 503, "service_unavailable")
    assert_nothing_stored(api)
    assert api.db.state.usage[api.owner] == (0, 0)  # given back (TD-022)


def test_a_database_error_at_registration_is_given_back(api: Api) -> None:
    api.db.fail_on[repo._INSERT_COLUMN_SQL] = lambda: psycopg.errors.DataError("bad value")
    assert api.upload().status_code == 500
    assert_nothing_stored(api)
    assert api.db.state.usage[api.owner] == (0, 0)


def test_an_unexpected_error_after_the_parse_counts(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(pipeline, "new_dataset_columns", broken)
    assert api.upload().status_code == 500
    assert_nothing_stored(api)
    assert api.db.state.usage[api.owner] == (0, 1)


def test_a_failed_refund_after_a_storage_error_still_returns_503(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    api.storage.fail_upload_on = 1
    api.db.fail_with_operational_error(usage_repo._REFUND_UPLOAD_SQL)
    assert_error_shape(api.upload(), 503, "service_unavailable")
    assert api.db.state.usage[api.owner] == (0, 1)
    assert any("could not give back an upload" in r.getMessage() for r in caplog.records)


def test_failed_cleanup_is_logged_and_the_original_error_returned(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    api.storage.fail_upload_on = 2
    api.storage.fail_delete = True
    assert_error_shape(api.upload(), 503, "service_unavailable")
    assert api.db.dataset_count() == 0
    assert any("could not remove" in r.getMessage() for r in caplog.records)


# ----- reads -----


def test_preview_returns_first_50_rows_with_raw_values(api: Api) -> None:
    dataset_id = api.uploaded()
    response = api.client.get(f"/api/datasets/{dataset_id}/preview", headers=api.auth(api.owner))
    assert response.status_code == 200, response.text
    body = strict_json(response.text)
    assert body["row_count"] == 1000
    assert len(body["rows"]) == 50
    assert body["columns"][1] == {"name": "transaction_date", "inferred_type": "date"}
    first = body["rows"][0]
    assert first[:2] == ["TX000001", "2025-06-01"]
    assert first[5] == 1 and first[6] == 112.99


def test_preview_row_count_comes_from_settings(build_api: ApiFactory) -> None:
    api = build_api(preview_rows=2)
    dataset_id = api.uploaded()
    response = api.client.get(f"/api/datasets/{dataset_id}/preview", headers=api.auth(api.owner))
    assert response.status_code == 200, response.text
    rows = strict_json(response.text)["rows"]
    assert [row[0] for row in rows] == ["TX000001", "TX000002"]


def test_profile_returns_the_stored_profile_and_roles(api: Api) -> None:
    dataset_id = api.uploaded()
    response = api.client.get(f"/api/datasets/{dataset_id}/profile", headers=api.auth(api.owner))
    assert response.status_code == 200
    body = strict_json(response.text)
    assert body["profile"]["row_count"] == 1000
    roles = {
        c["column_name"]: (c["suggested_role"], c["needs_confirmation"]) for c in body["columns"]
    }
    assert roles["sales_amount"] == ("revenue", False)
    assert roles["payment_method"] == ("attribute", True)


def test_storage_failure_on_preview_is_503(api: Api) -> None:
    dataset_id = api.uploaded()
    api.storage.fail_download = True
    response = api.client.get(f"/api/datasets/{dataset_id}/preview", headers=api.auth(api.owner))
    assert_error_shape(response, 503, "service_unavailable")


def _parquet_key(api: Api, dataset_id: uuid.UUID) -> str:
    return f"datasets/{api.owner}/{dataset_id}/v1.parquet"


def test_missing_parquet_object_is_404_not_a_retryable_503(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    dataset_id = api.uploaded()
    del api.storage.objects[_parquet_key(api, dataset_id)]
    with caplog.at_level("WARNING"):
        response = api.client.get(
            f"/api/datasets/{dataset_id}/preview", headers=api.auth(api.owner)
        )
    error = assert_error_shape(response, 404, "not_found")
    assert error["retry_after"] is None
    assert any("no object" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("content", [b"", b"not a parquet file", b"PAR1" + bytes(64) + b"PAR1"])
def test_corrupt_parquet_object_is_503_with_a_warning(
    api: Api, content: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    dataset_id = api.uploaded()
    api.storage.objects[_parquet_key(api, dataset_id)] = content
    with caplog.at_level("WARNING"):
        response = api.client.get(
            f"/api/datasets/{dataset_id}/preview", headers=api.auth(api.owner)
        )
    assert_error_shape(response, 503, "service_unavailable")
    warnings = [r for r in caplog.records if "parquet file could not be read" in r.getMessage()]
    assert warnings and all(r.levelname == "WARNING" for r in warnings)


def test_preview_text_cells_are_truncated_to_1000_characters(api: Api) -> None:
    long_note = "n" * 5_000
    content = f"id,note\n1,{long_note}\n2,short\n".encode()
    dataset_id = api.uploaded(content)
    response = api.client.get(f"/api/datasets/{dataset_id}/preview", headers=api.auth(api.owner))
    assert response.status_code == 200, response.text
    rows = strict_json(response.text)["rows"]
    assert rows[0][1] == "n" * 1_000
    assert rows[1][1] == "short"


def test_committed_upload_is_not_reported_as_failed_when_the_database_then_fails(
    api: Api,
) -> None:
    # Reads after the commit would fail; the response must not need them (TD-027).
    api.db.fail_with_operational_error(repo._READABLE_SQL)
    api.db.fail_with_operational_error(repo._COLUMNS_SQL)
    response = api.upload()
    assert response.status_code == 201, response.text
    uploaded = strict_json(response.text)
    assert api.db.dataset_count() == 1
    api.db.fail_on.clear()
    profile = api.client.get(
        f"/api/datasets/{uploaded['dataset_id']}/profile", headers=api.auth(api.owner)
    )
    assert profile.status_code == 200
    # Built from what was written, the response matches what a later read returns.
    assert uploaded["columns"] == strict_json(profile.text)["columns"]


@pytest.mark.parametrize("method", ["preview", "profile"])
def test_missing_dataset_is_404(api: Api, method: str) -> None:
    response = api.client.get(f"/api/datasets/{uuid.uuid4()}/{method}", headers=api.auth(api.owner))
    assert_error_shape(response, 404, "not_found")


def test_cross_user_access_is_404_everywhere(api: Api) -> None:
    dataset_id = api.uploaded()
    other = api.auth(api.stranger)
    for path in ("preview", "profile"):
        response = api.client.get(f"/api/datasets/{dataset_id}/{path}", headers=other)
        assert_error_shape(response, 404, "not_found")
    patch = api.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        json={"columns": [{"column_name": "category", "confirmed_role": "other"}]},
        headers=other,
    )
    assert_error_shape(patch, 404, "not_found")
    assert_error_shape(
        api.client.delete(f"/api/datasets/{dataset_id}", headers=other), 404, "not_found"
    )
    assert dataset_id in api.db.state.datasets
    assert len(api.storage.objects) == 2
    assert all(c["confirmed_role"] is None for c in api.db.state.columns)


def test_demo_is_readable_by_everyone_and_writable_by_no_one(api: Api) -> None:
    dataset_id = api.uploaded()  # owned by "owner", who plays the demo account here
    api.db.mark_demo(dataset_id)
    guest = api.auth(guest=True)
    for headers in (guest, api.auth(api.stranger)):
        for path in ("preview", "profile"):
            response = api.client.get(f"/api/datasets/{dataset_id}/{path}", headers=headers)
            assert response.status_code == 200, response.text
    body = {"columns": [{"column_name": "category", "confirmed_role": "other"}]}
    url = f"/api/datasets/{dataset_id}"
    assert_error_shape(
        api.client.patch(f"{url}/columns", json=body, headers=guest), 403, "guest_not_allowed"
    )
    assert_error_shape(api.client.delete(url, headers=guest), 403, "guest_not_allowed")
    for user in (api.stranger, api.owner):  # the demo owner cannot delete or edit it either
        headers = api.auth(user)
        assert_error_shape(
            api.client.patch(f"{url}/columns", json=body, headers=headers), 404, "not_found"
        )
        assert_error_shape(api.client.delete(url, headers=headers), 404, "not_found")
    assert api.db.state.datasets[dataset_id]["is_demo"] is True
    assert len(api.storage.objects) == 2


# ----- column roles -----


def test_patch_columns_sets_clears_and_keeps_fields(api: Api) -> None:
    dataset_id = api.uploaded()
    url = f"/api/datasets/{dataset_id}/columns"
    headers = api.auth(api.owner)
    first = api.client.patch(
        url,
        json={
            "columns": [
                {
                    "column_name": "payment_method",
                    "confirmed_role": "attribute",
                    "description": "  How the customer paid\u200b ",
                    "unit": None,
                },
                {"column_name": "sales_amount", "confirmed_role": "revenue", "unit": "CAD"},
            ]
        },
        headers=headers,
    )
    assert first.status_code == 200, first.text
    columns = {c["column_name"]: c for c in first.json()["columns"]}
    assert columns["payment_method"]["confirmed_role"] == "attribute"
    assert columns["payment_method"]["description"] == "How the customer paid"
    assert columns["sales_amount"]["unit"] == "CAD"

    second = api.client.patch(
        url,
        json={"columns": [{"column_name": "sales_amount", "confirmed_role": None}]},
        headers=headers,
    )
    columns = {c["column_name"]: c for c in second.json()["columns"]}
    assert columns["sales_amount"]["confirmed_role"] is None
    assert columns["sales_amount"]["unit"] == "CAD"  # not sent, so unchanged

    profile = api.client.get(f"/api/datasets/{dataset_id}/profile", headers=headers).json()
    persisted = {c["column_name"]: c for c in profile["columns"]}
    assert persisted["payment_method"]["confirmed_role"] == "attribute"


def test_a_confirmed_role_no_longer_needs_confirmation(api: Api) -> None:
    dataset_id = api.uploaded()
    url = f"/api/datasets/{dataset_id}/columns"
    headers = api.auth(api.owner)

    def payment_method(response: Any) -> dict[str, Any]:
        assert response.status_code == 200, response.text
        return next(c for c in response.json()["columns"] if c["column_name"] == "payment_method")

    profile_url = f"/api/datasets/{dataset_id}/profile"
    before = payment_method(api.client.get(profile_url, headers=headers))
    assert before["role_confidence"] < 0.8
    assert before["needs_confirmation"] is True

    body = {"columns": [{"column_name": "payment_method", "confirmed_role": "attribute"}]}
    assert (
        payment_method(api.client.patch(url, json=body, headers=headers))["needs_confirmation"]
        is False
    )
    assert (
        payment_method(api.client.get(profile_url, headers=headers))["needs_confirmation"] is False
    )

    body = {"columns": [{"column_name": "payment_method", "confirmed_role": None}]}
    assert (
        payment_method(api.client.patch(url, json=body, headers=headers))["needs_confirmation"]
        is True
    )


@pytest.mark.parametrize(
    "body",
    [
        {"columns": [{"column_name": "category", "confirmed_role": "boss"}]},
        {"columns": [{"column_name": "category", "unit": "x" * 41}]},
        {"columns": [{"column_name": "category", "description": "x" * 501}]},
        {"columns": []},
        {"columns": [{"column_name": "category"}, {"column_name": "category"}]},
    ],
)
def test_patch_columns_validates_input(api: Api, body: dict[str, Any]) -> None:
    dataset_id = api.uploaded()
    response = api.client.patch(
        f"/api/datasets/{dataset_id}/columns", json=body, headers=api.auth(api.owner)
    )
    assert_error_shape(response, 422, "invalid_parameters")


def test_patch_with_an_unknown_column_changes_nothing(api: Api) -> None:
    dataset_id = api.uploaded()
    response = api.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        json={
            "columns": [
                {"column_name": "category", "confirmed_role": "category"},
                {"column_name": "nope", "confirmed_role": "other"},
            ]
        },
        headers=api.auth(api.owner),
    )
    assert_error_shape(response, 422, "invalid_parameters")
    assert all(c["confirmed_role"] is None for c in api.db.state.columns)


@pytest.mark.parametrize(
    ("column", "role"),
    [
        ("category", "revenue"),
        ("product_name", "quantity"),
        ("sales_amount", "date"),
        ("transaction_date", "margin"),
    ],
)
def test_a_role_that_does_not_fit_the_column_type_is_refused(
    api: Api, column: str, role: str
) -> None:
    """TD-034: number roles need a number column and the date role a date column."""
    dataset_id = api.uploaded()
    response = api.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        json={
            "columns": [
                {"column_name": "payment_method", "confirmed_role": "attribute"},
                {"column_name": column, "confirmed_role": role},
            ]
        },
        headers=api.auth(api.owner),
    )
    error = assert_error_shape(response, 422, "invalid_parameters")
    assert "need a number column" in error["message"]
    assert all(c["confirmed_role"] is None for c in api.db.state.columns)


@pytest.mark.parametrize(
    ("column", "role"),
    [
        ("sales_amount", "revenue"),
        ("quantity", "quantity"),
        ("transaction_date", "date"),
        ("transaction_date", "attribute"),
        ("sales_amount", "identifier"),
    ],
)
def test_roles_that_fit_the_column_type_are_accepted(api: Api, column: str, role: str) -> None:
    dataset_id = api.uploaded()
    response = api.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        json={"columns": [{"column_name": column, "confirmed_role": role}]},
        headers=api.auth(api.owner),
    )
    assert response.status_code == 200, response.text


def test_guest_cannot_patch(api: Api) -> None:
    response = api.client.patch(
        f"/api/datasets/{uuid.uuid4()}/columns",
        json={"columns": [{"column_name": "a"}]},
        headers=api.auth(guest=True),
    )
    assert_error_shape(response, 403, "guest_not_allowed")


# ----- delete -----


def test_delete_removes_files_and_rows(api: Api) -> None:
    dataset_id = api.uploaded()
    keep = api.uploaded()
    url = f"/api/datasets/{dataset_id}"
    response = api.client.delete(url, headers=api.auth(api.owner))
    assert response.status_code == 204
    assert response.content == b""
    assert dataset_id not in api.db.state.datasets
    assert keep in api.db.state.datasets
    assert all(str(dataset_id) not in key for key in api.storage.objects)
    assert len(api.storage.objects) == 2
    assert_error_shape(api.client.delete(url, headers=api.auth(api.owner)), 404, "not_found")


def test_delete_commits_rows_before_removing_files(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    """A Storage failure after the commit leaves orphaned files (TD-021), never a ready
    dataset whose files are gone."""
    dataset_id = api.uploaded()
    api.storage.fail_delete = True
    response = api.client.delete(f"/api/datasets/{dataset_id}", headers=api.auth(api.owner))
    assert response.status_code == 204
    assert dataset_id not in api.db.state.datasets
    assert api.db.state.columns == []
    assert len(api.storage.objects) == 2  # left for the clean-up job
    assert any("deleted dataset" in r.getMessage() for r in caplog.records)
    order = [s for s in api.db.statements if s == repo._DELETE_DATASET_SQL]
    assert order and ("DELETE", "") in api.storage.calls


def test_delete_with_database_failure_keeps_the_files(api: Api) -> None:
    dataset_id = api.uploaded()
    api.db.fail_with_operational_error(repo._DELETE_DATASET_SQL)
    response = api.client.delete(f"/api/datasets/{dataset_id}", headers=api.auth(api.owner))
    assert_error_shape(response, 503, "service_unavailable")
    assert dataset_id in api.db.state.datasets
    assert len(api.storage.objects) == 2


def test_guest_cannot_delete(api: Api) -> None:
    response = api.client.delete(f"/api/datasets/{uuid.uuid4()}", headers=api.auth(guest=True))
    assert_error_shape(response, 403, "guest_not_allowed")


def test_upload_without_a_token_is_refused_before_the_body_is_read(api: Api) -> None:
    received: list[int] = []

    def body() -> Iterator[bytes]:
        for chunk in (b"--x\r\n", b"a" * 1000):
            received.append(len(chunk))
            yield chunk

    response = api.client.post(
        "/api/datasets",
        content=body(),
        headers={"Content-Type": "multipart/form-data; boundary=x"},
    )
    assert_error_shape(response, 401, "unauthorized")
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert api.db.state.usage == {}
    assert_nothing_stored(api)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/datasets"),
        ("get", "/api/datasets/{id}/preview"),
        ("get", "/api/datasets/{id}/profile"),
        ("patch", "/api/datasets/{id}/columns"),
        ("delete", "/api/datasets/{id}"),
    ],
)
def test_routes_require_a_token(api: Api, method: str, path: str) -> None:
    response = getattr(api.client, method)(path.format(id=uuid.uuid4()))
    assert_error_shape(response, 401, "unauthorized")


# ----- PATCH /columns: body cap before parsing (TD-048) -----

JSON_TYPE = {"Content-Type": "application/json"}


def _columns_path() -> str:
    return f"/api/datasets/{uuid.uuid4()}/columns"


def test_an_oversized_columns_patch_is_413_and_one_without_a_token_401(api: Api) -> None:
    body = b'{"columns": [{"column_name": "' + b"a" * MAX_COLUMNS_BODY + b'"}]}'
    large = api.client.patch(
        _columns_path(), content=body, headers={**api.auth(api.owner), **JSON_TYPE}
    )
    assert_error_shape(large, 413, "file_too_large")
    anonymous = api.client.patch(_columns_path(), content=body, headers=JSON_TYPE)
    assert_error_shape(anonymous, 401, "unauthorized")
    slash = _columns_path() + "/"
    trailing = api.client.patch(slash, content=body, headers={**api.auth(api.owner), **JSON_TYPE})
    assert_error_shape(trailing, 413, "file_too_large")
    assert_error_shape(
        api.client.patch(slash, content=body, headers=JSON_TYPE), 401, "unauthorized"
    )


def test_a_chunked_columns_patch_over_the_cap_is_cut_off(api: Api) -> None:
    def body() -> Iterator[bytes]:
        yield b'{"columns": [{"column_name": "'
        for _ in range(3):
            yield b"a" * (MAX_COLUMNS_BODY // 2)  # no Content-Length

    response = api.client.patch(
        _columns_path(), content=body(), headers={**api.auth(api.owner), **JSON_TYPE}
    )
    assert_error_shape(response, 413, "file_too_large")


def test_the_largest_valid_columns_patch_fits_under_the_cap(api: Api) -> None:
    dataset_id = api.uploaded()
    wide = "\U0001f600"  # outside the BMP: a 12-byte escape in ASCII-only JSON
    role = max(get_args(ColumnRole), key=len)
    columns = [
        {
            "column_name": f"{i:03d}" + wide * 197,
            "confirmed_role": role,
            "description": wide * 500,
            "unit": wide * 40,
        }
        for i in range(MAX_COLUMN_UPDATES)
    ]
    body = json.dumps({"columns": columns}).encode()
    assert len(body) < MAX_COLUMNS_BODY
    response = api.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        content=body,
        headers={**api.auth(api.owner), **JSON_TYPE},
    )
    # Parsed and validated by the route: these names are not in the dataset.
    error = assert_error_shape(response, 422, "invalid_parameters")
    assert "column name is not in this dataset" in error["message"]
