"""scripts/seed_demo.py on the fake database, Storage and admin API (no network, no AI).

The script's own code paths run unchanged: the fakes stand in for the connection pool, the
Storage HTTP API and the Supabase admin API. One full seed is made once per module and copied
for each test; the tests that need a seed of their own (both commit outcomes, recovery) run it.
The SQL itself is checked against the real database in tests/test_db_seed_demo.py.
"""

from __future__ import annotations

import copy
import csv
import importlib.util
import json
import pathlib
import sys
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest

import app.db.pool as pool_module
from app.db import Database
from app.db.repositories import datasets as datasets_repo
from app.db.repositories import demo as demo_repo
from app.storage import StorageClient
from tests.conftest import make_settings
from tests.fakes import DbState, FakeDatasetConnection, FakeDatasetDb, FakeStorage, _Result

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Key-shaped test strings are built at run time (tests/CLAUDE.md: gitleaks reads the history).
SECRET = "sb_" + "secret_" + "seed-test-not-a-key"  # the output must never show it
DB_PASSWORD = "seed-test-" + "db-password"
REF = "abcdefghijklmnopqrst"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("seed_demo", ROOT / "scripts" / "seed_demo.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["seed_demo"] = module
    spec.loader.exec_module(module)
    return module


seed_demo = _load_script()


# ----- the fake database's extra tables and statements -----


@dataclass
class Accounts:
    by_email: dict[str, tuple[uuid.UUID, bool, bool]] = field(default_factory=dict)
    banned: set[uuid.UUID] = field(default_factory=set)  # banned_until in the future


def _account(conn: FakeDatasetConnection, mark: str, email: str) -> _Result:
    assert mark == demo_repo.DEMO_MARK
    accounts: Accounts = conn.db.accounts  # type: ignore[attr-defined]
    found = accounts.by_email.get(email.lower())
    return _Result([(*found, found[0] in accounts.banned)] if found else [])


def _all_demo(conn: FakeDatasetConnection) -> _Result:
    rows = [(d["id"], d["user_id"]) for d in conn.state.datasets.values() if d["is_demo"]]
    return _Result(rows)


def _datasets(conn: FakeDatasetConnection, uid: uuid.UUID) -> _Result:
    rows = []
    for d in conn.state.datasets.values():
        if d["user_id"] != uid:
            continue
        v = conn.state.versions.get(d["current_version_id"]) or {}
        rows.append(
            (
                d["id"],
                d["name"],
                d["original_filename"],
                d["is_demo"],
                d["status"],
                v.get("id"),
                v.get("version_no"),
                v.get("kind"),
                v.get("status"),
                v.get("row_count"),
                v.get("parquet_path"),
                v.get("prep_steps_json"),
                sum(x["dataset_id"] == d["id"] for x in conn.state.versions.values()),
            )
        )
    return _Result(rows)


def _other_rows(conn: FakeDatasetConnection, uid: uuid.UUID, *_: Any) -> _Result:
    s = conn.state
    return _Result(
        [
            (
                sum(c["user_id"] == uid for c in s.conversations.values()),
                sum(r["user_id"] == uid for r in s.runs),
                sum(i["user_id"] == uid for i in s.insights.values()),
            )
        ]
    )


def _upsert_profile(conn: FakeDatasetConnection, *p: Any) -> _Result:
    uid, name, kind, industry, channels, country, region, currency, locale, tz, cats = p
    assert name == "Demo Retail Co."
    conn.state.profiles.setdefault(uid, uuid.uuid4())
    conn.state.business[uid] = (tz, locale, currency, country, region)
    conn.state.profile_text[uid] = (
        name,
        kind,
        industry,
        list(channels),
        country,
        region,
        currency,
        locale,
        tz,
        list(cats),
        None,
    )
    return _Result()


def _lock(conn: FakeDatasetConnection) -> _Result:
    return _Result([(None,)])


def _maintenance(on: bool) -> Callable[[FakeDatasetConnection], _Result]:
    def handler(conn: FakeDatasetConnection) -> _Result:
        conn.db.maintenance = on  # type: ignore[attr-defined]
        return _Result([("",)])

    return handler


def _set_demo(
    conn: FakeDatasetConnection, name: str, did: uuid.UUID, uid: uuid.UUID, vid: uuid.UUID
) -> _Result:
    if not conn.db.maintenance:  # type: ignore[attr-defined]
        # Migration 011 refuses flagging is_demo outside the maintenance hatch.
        raise psycopg.errors.RaiseException("the demo is read-only")
    d = conn.state.datasets.get(did)
    if (
        d is None
        or d["user_id"] != uid
        or d["current_version_id"] != vid
        or d["status"] != "ready"
        or d["is_demo"]
    ):
        return _Result()
    d.update(is_demo=True, name=name)
    return _Result([(did,)])


class SeedDb(FakeDatasetDb):
    handlers: dict[str, Callable[..., _Result]] = {
        **FakeDatasetDb.handlers,
        demo_repo._ACCOUNT_SQL: _account,
        demo_repo._ALL_DEMO_SQL: _all_demo,
        demo_repo._DATASETS_SQL: _datasets,
        demo_repo._OTHER_ROWS_SQL: _other_rows,
        demo_repo._UPSERT_PROFILE_SQL: _upsert_profile,
        demo_repo._LOCK_SEED_SQL: _lock,
        demo_repo._SET_DEMO_SQL: _set_demo,
        demo_repo._MAINTENANCE_ON_SQL: _maintenance(True),
        demo_repo._MAINTENANCE_OFF_SQL: _maintenance(False),
    }

    def __init__(self) -> None:
        super().__init__()
        self.accounts = Accounts()
        self.maintenance = False

    def add_account(self, *, marked: bool = True, anonymous: bool = False) -> uuid.UUID:
        uid = uuid.uuid4()
        self.accounts.by_email[seed_demo.DEMO_EMAIL] = (uid, anonymous, marked)
        return uid


# ----- the admin API -----


class FakeAdmin:
    def __init__(self, db: SeedDb) -> None:
        self.db = db
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.raise_timeout = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.path == "/auth/v1/admin/users" and request.method == "POST"
        if self.raise_timeout:
            raise httpx.ReadTimeout("timed out", request=request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error_code": "email_exists", "msg": "x"})
        body = json.loads(request.content)
        marked = body.get("app_metadata", {}).get(demo_repo.DEMO_MARK) is True
        uid = uuid.uuid4()
        self.db.accounts.by_email[body["email"].lower()] = (uid, False, marked)
        return httpx.Response(200, json={"id": str(uid)})


@dataclass
class World:
    db: SeedDb
    storage: FakeStorage
    admin: FakeAdmin
    svc: Any
    target: Any
    lines: list[str]

    def run(self, confirm: str | None = REF) -> int:
        self.lines.clear()
        try:
            return int(seed_demo.run(self.svc, self.target, confirm=confirm, out=self.lines.append))
        except seed_demo.SeedError as exc:
            self.lines.append(f"Stopped: {exc}")
            return 1

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def datasets(self) -> list[dict[str, Any]]:
        return list(self.db.state.datasets.values())


def _settings() -> Any:
    return make_settings(
        supabase_url=f"https://{REF}.supabase.co",
        supabase_secret_key=SECRET,
        database_url=(
            f"postgresql://postgres.{REF}:{DB_PASSWORD}@aws-0-ca-central-1.pooler.supabase.com"
            ":6543/postgres"
        ),
    )


def _world(monkeypatch: pytest.MonkeyPatch, state: DbState | None = None) -> World:
    db = SeedDb()
    if state is not None:
        db.state = state
    monkeypatch.setattr(pool_module, "ConnectionPool", db)
    settings = _settings()
    storage = FakeStorage()
    admin = FakeAdmin(db)
    svc = seed_demo.Services(
        settings=settings,
        database=Database(settings),
        storage=StorageClient(settings, transport=storage.transport()),
        http=httpx.Client(transport=httpx.MockTransport(admin.handle), timeout=5),
    )
    return World(db, storage, admin, svc, seed_demo.project_target(settings), [])


@dataclass(frozen=True)
class Seeded:
    state: DbState
    objects: dict[str, bytes]
    accounts: Accounts
    lines: list[str]
    code: int
    statements: list[str]
    maintenance_after: bool


@pytest.fixture(scope="module")
def seeded() -> Iterator[Seeded]:
    """One full seed on an empty project (the account is created by the admin API)."""
    with pytest.MonkeyPatch.context() as mp:
        world = _world(mp)
        code = world.run()
        yield Seeded(
            copy.deepcopy(world.db.state),
            dict(world.storage.objects),
            copy.deepcopy(world.db.accounts),
            list(world.lines),
            code,
            list(world.db.statements),
            world.db.maintenance,
        )


def _from(seeded: Seeded, monkeypatch: pytest.MonkeyPatch) -> World:
    world = _world(monkeypatch, copy.deepcopy(seeded.state))
    world.db.accounts = copy.deepcopy(seeded.accounts)
    world.storage.objects = dict(seeded.objects)
    return world


def _demo(world: World) -> dict[str, Any]:
    (demo,) = [d for d in world.datasets() if d["is_demo"]]
    return demo


# ----- a full seed -----


def test_a_seed_makes_the_demo_with_both_versions(seeded: Seeded) -> None:
    assert seeded.code == 0, seeded.lines
    (dataset,) = seeded.state.datasets.values()
    assert dataset["is_demo"] and dataset["name"] == "Demo Retail Co."
    assert dataset["original_filename"] == "demo_retail_clean.csv"
    versions = sorted(
        (v for v in seeded.state.versions.values() if v["dataset_id"] == dataset["id"]),
        key=lambda v: v["version_no"],
    )
    assert [(v["version_no"], v["kind"], v["status"]) for v in versions] == [
        (1, "original", "ready"),
        (2, "prepared", "ready"),
    ]
    assert dataset["current_version_id"] == versions[1]["id"]
    operations = [s["step"]["operation"] for s in versions[1]["prep_steps_json"]]
    assert sorted(operations) == sorted(seed_demo.OPERATIONS)
    assert versions[1]["row_count"] == 19883
    assert f"DEMO_DATASET_ID={dataset['id']}" in seeded.lines


def test_only_the_demo_flag_runs_with_the_maintenance_hatch_open(seeded: Seeded) -> None:
    """Migration 011: the hatch opens once, in the final step, right around set_demo_flag."""
    on, off = demo_repo._MAINTENANCE_ON_SQL, demo_repo._MAINTENANCE_OFF_SQL
    hatch = [q for q in seeded.statements if q in (on, off, demo_repo._SET_DEMO_SQL)]
    assert hatch == [on, demo_repo._SET_DEMO_SQL, off]
    assert seeded.statements.index(demo_repo._LOCK_SEED_SQL) < seeded.statements.index(on)
    assert seeded.maintenance_after is False


def test_version_2_adds_exactly_the_appendix_a_columns_and_no_margin(seeded: Seeded) -> None:
    dataset = next(iter(seeded.state.datasets.values()))
    v2 = dataset["current_version_id"]
    columns = {c["column_name"]: c for c in seeded.state.columns if c["dataset_version_id"] == v2}
    assert set(columns) == set(seed_demo.COLUMNS) | set(seed_demo.DERIVED)
    assert not any("margin" in name or "profit" in name for name in columns)
    for name, (role, description) in seed_demo.COLUMNS.items():
        assert (columns[name]["confirmed_role"], columns[name]["description"]) == (
            role,
            description,
        )
    assert all(columns[name]["is_derived"] for name in seed_demo.DERIVED)
    assert columns["net_sales"]["confirmed_role"] == "net_revenue"


def test_the_roles_fit_the_csv_columns(seeded: Seeded) -> None:
    dataset = next(iter(seeded.state.datasets.values()))
    v1 = next(
        v["id"]
        for v in seeded.state.versions.values()
        if v["dataset_id"] == dataset["id"] and v["version_no"] == 1
    )
    names = [c["column_name"] for c in seeded.state.columns if c["dataset_version_id"] == v1]
    assert names == list(seed_demo.COLUMNS)  # the CSV's columns in order, all covered


def test_the_profile_and_descriptions_match_the_csv() -> None:
    """The profile and the column descriptions reach the AI: they must describe the data."""
    with seed_demo.CSV_PATH.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    channels = {r["sales_channel"] for r in rows}
    categories = {r["category"] for r in rows}
    stores = {r["store_location"] for r in rows}
    profile = seed_demo.PROFILE
    assert sorted(profile.sales_channels) == sorted(channels)
    assert sorted(profile.product_categories) == sorted(categories)
    assert all(r["store_location"] for r in rows)  # "filled for every channel"
    channel_text = seed_demo.COLUMNS["sales_channel"][1].lower()
    assert all(c.lower() in channel_text for c in channels)
    descriptions = " ".join(text for _, text in seed_demo.COLUMNS.values())
    assert not any(store in descriptions for store in stores)


def test_a_wrong_profile_is_reported_and_left_alone(
    seeded: Seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _from(seeded, monkeypatch)
    uid = seeded.accounts.by_email[seed_demo.DEMO_EMAIL][0]
    row = list(world.db.state.profile_text[uid])
    row[3] = ["Online", "In-store"]  # sales channels
    row[9] = []  # product categories
    world.db.state.profile_text[uid] = tuple(row)
    before = copy.deepcopy(world.db.state)
    assert world.run() == 1
    assert "differs in: sales_channels, product_categories" in world.text
    assert "DEMO_DATASET_ID" not in world.text and world.db.state == before


def test_the_account_is_created_marked_and_the_profile_is_canadian(seeded: Seeded) -> None:
    uid, anonymous, marked = seeded.accounts.by_email[seed_demo.DEMO_EMAIL]
    assert marked and not anonymous
    assert seeded.state.business[uid] == ("America/Toronto", "en-CA", "CAD", "Canada", "Ontario")


def test_the_admin_request_marks_the_account_and_keeps_the_password_out_of_sight(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = _world(monkeypatch)
    world.admin.status = 422  # stop right after the request
    assert world.run() == 1
    (request,) = world.admin.requests
    body = json.loads(request.content)
    assert body["email"] == seed_demo.DEMO_EMAIL and body["email_confirm"] is True
    assert body["app_metadata"] == {demo_repo.DEMO_MARK: True}
    assert request.headers["apikey"] == SECRET and "authorization" not in request.headers
    printed = world.text + capsys.readouterr().out
    assert body["password"] not in printed and SECRET not in printed
    assert "HTTP 422 (email_exists)" in world.text


# ----- running it again -----


def test_a_second_run_changes_nothing_and_reports_the_same_id(
    seeded: Seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _from(seeded, monkeypatch)
    before = copy.deepcopy(world.db.state)
    assert world.run() == 0, world.text
    assert world.db.state == before
    assert world.admin.requests == []
    assert "already seeded" in world.text
    assert f"DEMO_DATASET_ID={_demo(world)['id']}" in world.lines
    assert not any(method in ("POST", "DELETE") for method, _ in world.storage.calls)
    # Read-only: the hatch is never opened when the demo already exists.
    assert demo_repo._MAINTENANCE_ON_SQL not in world.db.statements


@pytest.mark.parametrize("confirm", [REF, None], ids=["real_run", "dry_run"])
def test_a_missing_ban_is_a_warning_and_a_ban_is_reported(
    seeded: Seeded, monkeypatch: pytest.MonkeyPatch, confirm: str | None
) -> None:
    expected_code = 0 if confirm else 2
    world = _from(seeded, monkeypatch)
    assert world.run(confirm=confirm) == expected_code, world.text
    assert "Warning: the demo account is not banned" in world.text
    assert seed_demo.BAN_DOC in world.text
    world.db.accounts.banned.add(world.db.accounts.by_email[seed_demo.DEMO_EMAIL][0])
    assert world.run(confirm=confirm) == expected_code, world.text
    assert "Ban: the demo account is banned in Supabase Auth." in world.lines
    assert "not banned" not in world.text


def test_already_seeded_needs_version_2s_file(
    seeded: Seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _from(seeded, monkeypatch)
    v2 = world.db.state.versions[_demo(world)["current_version_id"]]
    del world.storage.objects[v2["parquet_path"]]
    assert world.run() == 1
    assert "version 2's file is missing in Storage" in world.text
    assert "already seeded" not in world.text and "DEMO_DATASET_ID" not in world.text


def test_a_storage_outage_is_not_reported_as_seeded(
    seeded: Seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _from(seeded, monkeypatch)
    world.storage.fail_download = True
    assert world.run() == 1
    assert "could not be checked" in world.text and "DEMO_DATASET_ID" not in world.text


def test_a_demo_with_other_steps_is_reported_and_left_alone(
    seeded: Seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _from(seeded, monkeypatch)
    v2 = world.db.state.versions[_demo(world)["current_version_id"]]
    v2["prep_steps_json"] = v2["prep_steps_json"][:2]
    before = copy.deepcopy(world.db.state)
    assert world.run() == 1
    assert "version 2's steps are" in world.text and "repairing a broken demo" in world.text
    assert world.db.state == before


# ----- the dry run -----


def test_the_dry_run_on_an_empty_project_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _world(monkeypatch)
    assert world.run(confirm=None) == 2
    assert world.db.state == DbState() and world.admin.requests == []
    assert world.storage.calls == []
    assert "no account" in world.text and "create the account" in world.text
    assert f"--confirm-project {REF}" in world.text


def test_the_dry_run_checks_a_seeded_demo(seeded: Seeded, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _from(seeded, monkeypatch)
    assert world.run(confirm=None) == 2
    assert "Check: the demo is complete." in world.text
    assert not any(method in ("POST", "DELETE") for method, _ in world.storage.calls)


def test_the_dry_run_reports_a_leftover(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _world(monkeypatch)
    world.db.add_account()
    world.db.fail_with_operational_error(demo_repo._LOCK_SEED_SQL)
    assert world.run() == 1  # version 1 stays behind
    assert world.run(confirm=None) == 2
    assert "unfinished version 1" in world.text and "delete the unfinished dataset" in world.text


def test_a_wrong_confirmation_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _world(monkeypatch)
    assert world.run(confirm="someotherproject0000") == 1
    assert "does not match" in world.text
    assert world.db.statements == [] and world.admin.requests == []


# ----- never another account -----


def test_an_unmarked_account_with_the_email_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _world(monkeypatch)
    world.db.add_account(marked=False)
    assert world.run() == 1
    assert "did not create it" in world.text
    assert world.db.state == DbState() and world.admin.requests == []


def test_a_guest_account_with_the_email_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _world(monkeypatch)
    world.db.add_account(anonymous=True)
    assert world.run() == 1
    assert "guest" in world.text and world.db.state == DbState()


def test_another_accounts_demo_stops_the_run(
    seeded: Seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _from(seeded, monkeypatch)
    _demo(world)["user_id"] = uuid.uuid4()  # the demo now belongs to someone else
    before = copy.deepcopy(world.db.state)
    assert world.run() == 1
    assert "owned by another account" in world.text
    assert world.db.state == before


@pytest.mark.parametrize(
    ("name", "filename", "version_no"),
    [
        ("My shop", "demo_retail_clean.csv", 1),  # renamed by someone: not ours
        ("demo_retail_clean", "sales.csv", 1),  # another file
        ("demo_retail_clean", "demo_retail_clean.csv", 2),  # prepared further: not a leftover
    ],
)
def test_anything_unexpected_on_the_account_stops_the_run_and_is_listed(
    seeded: Seeded,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    filename: str,
    version_no: int,
) -> None:
    world = _from(seeded, monkeypatch)
    demo = _demo(world)
    demo.update(is_demo=False, name=name, original_filename=filename)
    world.db.state.versions[demo["current_version_id"]]["version_no"] = version_no
    before = copy.deepcopy(world.db.state)
    objects = dict(world.storage.objects)
    assert world.run() == 1
    assert "did not expect" in world.text and str(demo["id"]) in world.text
    assert world.db.state == before and world.storage.objects == objects


def test_conversations_on_the_account_stop_the_run(
    seeded: Seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _from(seeded, monkeypatch)
    uid = seeded.accounts.by_email[seed_demo.DEMO_EMAIL][0]
    world.db.state.conversations[uuid.uuid4()] = {"user_id": uid}
    assert world.run() == 1
    assert "1 conversations" in world.text


# ----- an interrupted run, and the final commit -----


def _demo_files(world: World) -> set[str]:
    return {k for k in world.storage.objects if "/versions/" in k}


def test_a_run_stopped_before_the_final_commit_is_recovered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _world(monkeypatch)
    world.db.fail_with_operational_error(demo_repo._SET_DEMO_SQL)
    assert world.run() == 1
    (leftover,) = world.datasets()
    assert not leftover["is_demo"] and leftover["name"] == "demo_retail_clean"
    assert _demo_files(world) == set()  # failed before the commit: version 2's file removed
    assert len([v for v in world.db.state.versions.values()]) == 1  # all of it rolled back
    assert not any(c["confirmed_role"] for c in world.db.state.columns)
    world.db.fail_on.clear()
    assert world.run() == 0, world.text
    assert f"Deleted the unfinished dataset {leftover['id']}" in world.text
    (demo,) = world.datasets()
    assert demo["is_demo"] and demo["id"] != leftover["id"]
    assert not any(str(leftover["id"]) in key for key in world.storage.objects)


def test_a_commit_that_never_landed_removes_version_2s_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _world(monkeypatch)
    world.db.add_account()
    calls = {"n": 0}

    def fail_final(state: DbState) -> None:
        calls["n"] += 1
        world.db.fail_commit = True  # this transaction's commit is lost before it lands

    world.db.before[demo_repo._LOCK_SEED_SQL] = fail_final
    assert world.run() == 1
    assert calls["n"] == 1
    assert "was not saved" in world.text and "removed" in world.text
    assert _demo_files(world) == set()
    (leftover,) = world.datasets()
    assert not leftover["is_demo"]
    assert world.run() == 0, world.text  # and the next run recovers
    assert _demo(world)["id"] != leftover["id"]


def test_a_commit_whose_answer_was_lost_keeps_the_file_and_the_rerun_finds_the_demo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _world(monkeypatch)
    world.db.add_account()

    def lose_ack(state: DbState) -> None:
        world.db.lose_commit_ack = True  # the commit lands, its acknowledgement does not

    world.db.before[demo_repo._LOCK_SEED_SQL] = lose_ack
    assert world.run() == 1
    assert "may have been saved" in world.text and "file was kept" in world.text
    assert "DEMO_DATASET_ID" not in world.text
    demo = _demo(world)
    assert world.db.state.versions[demo["current_version_id"]]["parquet_path"] in (
        world.storage.objects
    )
    assert world.run() == 0, world.text
    assert "already seeded" in world.text and f"DEMO_DATASET_ID={demo['id']}" in world.lines


def test_a_commit_that_cannot_be_checked_keeps_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _world(monkeypatch)
    world.db.add_account()

    def lose_check(state: DbState) -> None:
        world.db.fail_commit = True
        world.db.fail_with_operational_error(datasets_repo._READABLE_VERSION_SQL)

    world.db.before[demo_repo._LOCK_SEED_SQL] = lose_check
    assert world.run() == 1
    assert "may have been saved" in world.text
    assert len(_demo_files(world)) == 1  # unknown outcome: the file stays, and is reported


# ----- the target project and the settings -----


def test_the_target_is_read_from_both_addresses() -> None:
    target = seed_demo.project_target(_settings())
    assert target.ref == REF and target.supabase_host == f"{REF}.supabase.co"
    assert DB_PASSWORD not in repr(target)


@pytest.mark.parametrize(
    "database_url",
    [
        "postgresql://postgres.zzzzzzzzzzzzzzzzzzzz:pw@aws-0-ca-central-1.pooler.supabase.com:6543/postgres",
        "postgresql://postgres:pw@db.zzzzzzzzzzzzzzzzzzzz.supabase.co:5432/postgres",
        "postgresql://test:test@127.0.0.1:5432/test",
        f"postgresql://postgres.{REF}:pw@db.example.net:6543/postgres",  # not a Supabase host
    ],
)
def test_addresses_of_different_projects_stop_the_script(database_url: str) -> None:
    settings = make_settings(supabase_url=f"https://{REF}.supabase.co", database_url=database_url)
    with pytest.raises(seed_demo.SeedError, match="same Supabase project"):
        seed_demo.project_target(settings)


def test_the_direct_database_address_is_accepted() -> None:
    settings = make_settings(
        supabase_url=f"https://{REF}.supabase.co",
        database_url=f"postgresql://postgres:pw@db.{REF}.supabase.co:5432/postgres",
    )
    assert seed_demo.project_target(settings).ref == REF


def test_invalid_settings_show_field_names_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("SUPABASE_URL", "DATABASE_URL", "ANTHROPIC_API_KEY", "CORS_ORIGINS"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", SECRET)
    monkeypatch.setenv("SUPABASE_URL", f"http://{SECRET}.example")  # invalid: http
    monkeypatch.chdir(pathlib.Path(__file__).parent)  # no .env here
    lines: list[str] = []
    assert seed_demo.main([], out=lines.append) == 1
    text = "\n".join(lines) + capsys.readouterr().out
    assert "settings are incomplete or invalid" in text and "supabase_url" in text
    assert SECRET not in text


def test_settings_naming_two_projects_stop_the_seed_with_the_reason_and_no_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The seed runs with production settings (APP_ENV unset), so the API's own check (TD-117)
    # stops it before anything is read or written.
    other = "zzzzzzzzzzzzzzzzzzzz"
    database_url = (
        f"postgresql://postgres.{other}:{DB_PASSWORD}@aws-0-ca-central-1.pooler.supabase.com"
        ":6543/postgres"
    )
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("SUPABASE_URL", f"https://{REF}.supabase.co")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", SECRET)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-used")
    monkeypatch.setenv("CORS_ORIGINS", "https://salesinplain.lovable.app")
    monkeypatch.chdir(pathlib.Path(__file__).parent)  # no .env here
    lines: list[str] = []
    assert seed_demo.main([], out=lines.append) == 1
    text = "\n".join(lines) + capsys.readouterr().out
    assert f"DATABASE_URL names Supabase project {other} but SUPABASE_URL names {REF}" in text
    assert DB_PASSWORD not in text and database_url not in text and SECRET not in text


def test_a_database_url_the_parser_cannot_encode_stops_the_seed() -> None:
    # UnicodeEncodeError (a ValueError) from conninfo_to_dict becomes the seed's own message.
    settings = make_settings(
        supabase_url=f"https://{REF}.supabase.co",
        database_url=f"postgresql://postgres.{REF}:{DB_PASSWORD}@h/d\ud800",
    )
    with pytest.raises(seed_demo.SeedError) as caught:
        seed_demo.project_target(settings)
    assert "could not be read" in str(caught.value)
    assert DB_PASSWORD not in str(caught.value)


def test_an_unreadable_database_url_stops_without_echoing_it() -> None:
    settings = make_settings(
        supabase_url=f"https://{REF}.supabase.co",
        database_url="postgresql://[broken/" + DB_PASSWORD,
    )
    with pytest.raises(seed_demo.SeedError) as caught:
        seed_demo.project_target(settings)
    assert "nothing was done" in str(caught.value)
    assert DB_PASSWORD not in str(caught.value)


@pytest.mark.parametrize("change", ["no_current_version", "two_versions"])
def test_a_leftover_lookalike_with_other_versions_stops_the_run(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    world = _world(monkeypatch)
    world.db.add_account()
    world.db.fail_with_operational_error(demo_repo._LOCK_SEED_SQL)
    assert world.run() == 1  # an interrupted run's version 1
    (leftover,) = world.datasets()
    if change == "no_current_version":
        leftover["current_version_id"] = None
    else:
        extra = uuid.uuid4()
        world.db.state.versions[extra] = {
            **world.db.state.versions[leftover["current_version_id"]],
            "id": extra,
            "version_no": 2,
        }
    world.db.fail_on.clear()
    before = copy.deepcopy(world.db.state)
    assert world.run() == 1
    assert "did not expect" in world.text and str(leftover["id"]) in world.text
    assert world.db.state == before


def test_a_dataset_changed_during_the_final_step_stops_with_the_recovery_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _world(monkeypatch)
    world.db.add_account()
    world.db.fail_on[demo_repo._LOCK_SEED_SQL] = datasets_repo.VersionChangedError
    assert world.run() == 1
    assert "dataset changed meanwhile" in world.text and "next run deletes it" in world.text
    assert _demo_files(world) == set()


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment main() reads its settings from (as the owner's .env would)."""
    settings = _settings()
    values = {
        "SUPABASE_URL": settings.supabase_url,
        "SUPABASE_" + "SECRET_KEY": SECRET,
        "DATABASE_URL": settings.database_url.get_secret_value(),
        "ANTHROPIC_" + "API_KEY": "not-" + "a-key",
        "CORS_ORIGINS": "https://retailinsight.lovable.app",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(pathlib.Path(__file__).parent)  # no .env here


def test_main_seeds_end_to_end_and_never_prints_a_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = _world(monkeypatch)
    _env(monkeypatch)
    lines: list[str] = []
    code = seed_demo.main(["--confirm-project", REF], out=lines.append, connect=lambda _: world.svc)
    text = "\n".join(lines) + capsys.readouterr().out
    assert code == 0, text
    assert f"Supabase project: {REF}" in text and "pooler.supabase.com" in text
    assert f"DEMO_DATASET_ID={_demo(world)['id']}" in lines
    assert SECRET not in text and DB_PASSWORD not in text
    password = json.loads(world.admin.requests[0].content)["password"]
    assert password not in text


def test_main_reports_an_unexpected_error_and_does_not_swallow_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _world(monkeypatch)
    world.db.add_account()
    world.db.fail_on[demo_repo._ALL_DEMO_SQL] = lambda: RuntimeError("boom")
    _env(monkeypatch)
    lines: list[str] = []
    with pytest.raises(RuntimeError):
        seed_demo.main(["--confirm-project", REF], out=lines.append, connect=lambda _: world.svc)
    assert "Stopped by an unexpected RuntimeError" in "\n".join(lines)


def test_admin_timeout_says_the_account_may_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _world(monkeypatch)
    world.admin.raise_timeout = True
    assert world.run() == 1
    assert "may exist now" in world.text and "ReadTimeout" in world.text
    assert world.db.state == DbState()


def test_the_script_never_imports_the_ai_client() -> None:
    import subprocess

    script = str(ROOT / "scripts" / "seed_demo.py")
    code = (
        "import importlib.util, sys; "
        f"spec = importlib.util.spec_from_file_location('s', {script!r}); "
        "m = importlib.util.module_from_spec(spec); sys.modules['s'] = m; "
        "spec.loader.exec_module(m); "
        "print('anthropic' in sys.modules, 'app.ai' in sys.modules)"
    )
    result = subprocess.run(  # noqa: S603 - our own interpreter and script
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, check=True
    )
    assert result.stdout.split() == ["False", "False"]
