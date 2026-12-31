"""Seed the shared demo dataset "Demo Retail Co." (PRD 9.2 and Appendix A; build step 7.1).

Usage, from the repository folder, with the .env of the project to seed:
  uv run --env-file .env python scripts/seed_demo.py
      Dry run: shows the project, what it found and what a real run would do. Changes nothing.
  uv run --env-file .env python scripts/seed_demo.py --confirm-project <ref>
      Seeds the project whose ref was shown by the dry run.

What a real run does, through the same code as the API (no AI calls, no question counted):
 1. Finds the demo account (DEMO_EMAIL) or creates it through the Supabase admin API, marked in
    app_metadata (DEMO_MARK). An account with this email without the mark, or a guest, stops
    the run: the script never works on an account it did not make.
 2. Writes the account's business profile (Canada, Ontario, CAD, America/Toronto).
 3. Deletes what an earlier, interrupted run left: a non-demo dataset of the marked account
    named after the upload, with the upload's file name and only version 1. Anything else the
    account holds stops the run and is listed; nothing is deleted then.
 4. Uploads sample-data/demo_retail_clean.csv as version 1 (the upload pipeline).
 5. Makes version 2 with Enrich (date parts, calendar features, net sales; no gross margin) and
    stores it with one transaction that also confirms the column roles and descriptions,
    renames the dataset to "Demo Retail Co." and sets is_demo. Guests see the demo only once
    that transaction has committed, so a stopped run never leaves a half-made demo visible.
 6. Checks the result (rows, columns and steps in the database, and version 2's file in
    Storage) and prints DEMO_DATASET_ID.
A second run finds the demo, checks it the same way and changes nothing.
Every run also reports whether the demo account is banned in Supabase Auth (TD-100; the owner
bans it in the dashboard). A missing ban is a warning, not a stop.

It prints no key, password or connection string. Exit codes: 0 seeded or already seeded,
1 stopped (the message says why and what was left), 2 dry run.
"""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import pathlib
import secrets
import sys
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import psycopg
import pyarrow.parquet as pq
from psycopg.conninfo import conninfo_to_dict
from pydantic import ValidationError

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.db.repositories.business_profiles import (  # noqa: E402
    ProfileText,
    get_business_profile,
)
from app.db.repositories.datasets import (  # noqa: E402
    NewPreparedVersion,
    PreparedVersion,
    VersionChangedError,
    create_prepared_version,
    delete_dataset,
    get_owned_dataset,
    get_readable_dataset,
    list_columns,
    update_columns,
)
from app.db.repositories.demo import (  # noqa: E402
    DEMO_MARK,
    AccountDataset,
    DemoAccount,
    DemoProfile,
    OtherRows,
    account_datasets,
    demo_datasets,
    demo_maintenance,
    find_account,
    lock_seed,
    other_rows,
    set_demo_flag,
    upsert_profile,
)
from app.errors import AppError  # noqa: E402
from app.frames import FrameCache, LoadedDataset, load_owned_dataset  # noqa: E402
from app.ingestion.filenames import dataset_name  # noqa: E402
from app.ingestion.pipeline import prepare_upload, store_and_register  # noqa: E402
from app.preparation.runner import validate_steps  # noqa: E402
from app.preparation.service import (  # noqa: E402
    MaybeSavedError,
    build_output,
    enrich_settings,
    store_version,
)
from app.profiling.roles import role_fits_type  # noqa: E402
from app.schemas.datasets import ColumnRole, ColumnUpdate  # noqa: E402
from app.schemas.preparation import (  # noqa: E402
    AddCalendarFeatures,
    AddDateParts,
    AddNetSales,
    PrepStep,
)
from app.storage import StorageClient, StorageError, StorageObjectMissingError  # noqa: E402

DEMO_EMAIL = "retailinsight-demo@example.com"  # reserved domain: no mail is ever sent
DATASET_NAME = "Demo Retail Co."
UPLOAD_NAME = "demo_retail_clean.csv"
LEFTOVER_NAME = dataset_name(UPLOAD_NAME)  # version 1's name until the final step renames it
CSV_PATH = ROOT / "sample-data" / UPLOAD_NAME
MANIFEST_PATH = ROOT / "sample-data" / "manifest.json"
SECRET_PREFIX = "sb_secret_"  # noqa: S105 - a key prefix, not a key
REPAIR_HINT = "See docs/build-log.md, 'Demo seed: repairing a broken demo by hand'."
BAN_DOC = "docs/lovable/td-100-demo-guard.md"

PROFILE = DemoProfile(
    business_name="Demo Retail Co.",
    business_type="Retail",
    industry="General merchandise",
    sales_channels=["Online", "In-store", "Marketplace"],
    country="Canada",
    region="Ontario",
    currency="CAD",
    locale="en-CA",
    timezone="America/Toronto",
    product_categories=[
        "Apparel",
        "Beauty",
        "Books & Stationery",
        "Electronics",
        "Grocery",
        "Home & Kitchen",
        "Sports & Outdoors",
        "Toys & Games",
    ],
)

# PRD Appendix A: every column's role and a short description, confirmed in the final step.
COLUMNS: dict[str, tuple[ColumnRole, str]] = {
    "transaction_id": ("identifier", "Unique order-line identifier."),
    "transaction_date": ("date", "Date of sale."),
    "product_id": ("identifier", "Product identifier."),
    "product_name": ("product", "Product name."),
    "category": ("category", "Product category."),
    "quantity": ("quantity", "Units sold on the line."),
    "unit_price": ("unit_price", "Price per unit before discount, in CAD."),
    "discount_amount": ("discount", "Discount for the whole line, in CAD."),
    "sales_amount": ("revenue", "Gross sales for the line (quantity x unit price), in CAD."),
    "cost_amount": ("cost", "Cost of goods for the whole line, in CAD."),
    "sales_channel": ("channel", "Online, in-store or marketplace."),
    "store_location": ("location", "Store linked to the sale; filled for every channel."),
    "payment_method": ("other", "Payment category only; never card numbers."),
}
STEPS: list[PrepStep] = [
    AddDateParts(operation="add_date_parts", column="transaction_date"),
    AddCalendarFeatures(operation="add_calendar_features", column="transaction_date"),
    AddNetSales(
        operation="add_net_sales",
        column="sales_amount",
        discount_column="discount_amount",
        definition="subtract_discount",
    ),
]
OPERATIONS = frozenset({"add_date_parts", "add_calendar_features", "add_net_sales"})
# PRD Appendix A: what the enriched version adds (and no gross margin).
DERIVED = (
    "year",
    "quarter",
    "month",
    "week",
    "day_of_week",
    "is_weekend",
    "is_public_holiday",
    "holiday_name",
    "is_holiday_week",
    "season",
    "net_sales",
)
EXPECTED_COLUMNS = frozenset(COLUMNS) | frozenset(DERIVED)

Out = Callable[[str], None]


class SeedError(Exception):
    """A stop with a message for the owner: what was found, what was (not) done."""


# ----- the target project -----


@dataclass(frozen=True)
class Target:
    ref: str
    supabase_host: str
    database_host: str


def _supabase_ref(url: str) -> str | None:
    host = urlsplit(url).hostname or ""
    if urlsplit(url).scheme != "https" or not host.endswith(".supabase.co"):
        return None
    ref = host.removesuffix(".supabase.co")
    return ref if ref and "." not in ref else None


def project_target(settings: Settings) -> Target:
    """The project both SUPABASE_URL and DATABASE_URL point to; stops when they differ."""
    ref = _supabase_ref(settings.supabase_url)
    if ref is None:
        raise SeedError("SUPABASE_URL is not a Supabase project address; nothing was done.")
    try:
        info = conninfo_to_dict(settings.database_url.get_secret_value())
    except psycopg.ProgrammingError:
        raise SeedError("DATABASE_URL could not be read; nothing was done.") from None
    user, host = str(info.get("user") or ""), str(info.get("host") or "")
    if user.startswith("postgres.") and host.endswith(".pooler.supabase.com"):  # the pooler
        db_ref: str | None = user.removeprefix("postgres.")
    elif host.startswith("db.") and host.endswith(".supabase.co"):  # the direct address
        db_ref = host.removeprefix("db.").removesuffix(".supabase.co")
    else:
        db_ref = None
    if db_ref != ref:
        raise SeedError(
            "SUPABASE_URL and DATABASE_URL do not point to the same Supabase project; "
            "nothing was done."
        )
    return Target(ref=ref, supabase_host=f"{ref}.supabase.co", database_host=host)


# ----- what is there -----


@dataclass(frozen=True)
class Found:
    account: DemoAccount | None
    demo_owners: list[tuple[UUID, UUID]]  # (dataset id, owner id) of every demo dataset
    datasets: list[AccountDataset]  # the account's (empty without a marked account)
    rows: OtherRows | None


@dataclass(frozen=True)
class Decision:
    create_account: bool
    leftovers: list[AccountDataset]
    demo: AccountDataset | None


def inspect(database: Database) -> Found:
    """Read-only."""
    with database.connection() as conn:
        account = find_account(conn, email=DEMO_EMAIL)
        owners = demo_datasets(conn)
        if account is None or not account.marked or account.is_anonymous:
            return Found(account, owners, [], None)
        datasets = account_datasets(conn, user_id=account.user_id)
        rows = other_rows(conn, user_id=account.user_id)
    return Found(account, owners, datasets, rows)


def _is_leftover(d: AccountDataset) -> bool:
    """Version 1 of an interrupted run: the upload's name and file name, never renamed or
    flagged (the final step does both with version 2 in one transaction), and no other
    version."""
    return (
        not d.is_demo
        and d.name == LEFTOVER_NAME
        and d.original_filename == UPLOAD_NAME
        and d.version_no == 1
        and d.version_kind == "original"
        and d.version_count == 1
    )


def _listed(d: AccountDataset) -> str:
    return (
        f"dataset {d.dataset_id} (name {d.name!r}, file {d.original_filename!r}, "
        f"demo {d.is_demo}, version {d.version_no})"
    )


def decide(found: Found) -> Decision:
    """What a real run would do, or SeedError when the script must not touch anything."""
    account = found.account
    if account is not None and account.is_anonymous:
        raise SeedError(
            f"The account {DEMO_EMAIL} is a guest (anonymous) account. The demo must belong to "
            "a registered account; nothing was done."
        )
    if account is not None and not account.marked:
        raise SeedError(
            f"An account {DEMO_EMAIL} exists but this script did not create it (no "
            f"{DEMO_MARK} mark in its app_metadata). The script never works on another "
            "account; nothing was done."
        )
    mine = account.user_id if account is not None else None
    others = [d for d, owner in found.demo_owners if owner != mine]
    if others:
        raise SeedError(
            "Demo datasets owned by another account exist: "
            + ", ".join(str(d) for d in others)
            + ". The script does not change them; nothing was done."
        )
    if found.rows is not None and not found.rows.empty:
        r = found.rows
        raise SeedError(
            f"The demo account holds {r.conversations} conversations, {r.runs} runs and "
            f"{r.insights} saved insights, which this script never makes. Nothing was done."
        )
    demos = [d for d in found.datasets if d.is_demo]
    leftovers = [d for d in found.datasets if _is_leftover(d)]
    unexpected = [d for d in found.datasets if not d.is_demo and not _is_leftover(d)]
    if unexpected or len(demos) > 1:
        listed = "; ".join(_listed(d) for d in [*unexpected, *demos[1:]])
        raise SeedError(
            f"The demo account holds datasets this script did not expect: {listed}. "
            "Nothing was deleted or changed."
        )
    return Decision(
        create_account=account is None, leftovers=leftovers, demo=demos[0] if demos else None
    )


def describe(found: Found, decision: Decision) -> list[str]:
    lines = []
    if found.account is None:
        lines.append(f"Found: no account {DEMO_EMAIL}.")
    else:
        lines.append(f"Found: the demo account {found.account.user_id} (marked by this script).")
    for d in decision.leftovers:
        lines.append(f"Found: an unfinished version 1 from an earlier run: {_listed(d)}.")
    if decision.demo is not None:
        lines.append(f"Found: the demo dataset {decision.demo.dataset_id}.")
    lines.append("A real run would:")
    if decision.create_account:
        lines.append(f"  - create the account {DEMO_EMAIL} (admin API, marked {DEMO_MARK})")
    for d in decision.leftovers:
        lines.append(f"  - delete the unfinished dataset {d.dataset_id} and its files")
    if decision.demo is not None:
        lines.append("  - check the demo (database and version 2's file) and change nothing")
    else:
        lines.append("  - write the business profile (Canada, Ontario, CAD, America/Toronto)")
        lines.append(f"  - upload {UPLOAD_NAME} as version 1")
        lines.append(
            "  - make version 2 (date parts, calendar features, net sales), confirm the column "
            f"roles, rename the dataset to {DATASET_NAME!r} and set is_demo, in one transaction"
        )
    return lines


# ----- the demo account -----


def _admin_headers(secret: str) -> dict[str, str]:
    # New secret keys go in the apikey header only (as app/storage/client.py does).
    headers = {"apikey": secret}
    if not secret.startswith(SECRET_PREFIX):
        headers["Authorization"] = f"Bearer {secret}"
    return headers


def _error_code(response: httpx.Response) -> str:
    """An error code from the reply, never its text."""
    try:
        body = response.json()
        code = body.get("error_code") or body.get("code") if isinstance(body, dict) else None
    except ValueError:
        code = None
    return str(code or "?")[:60]


def create_account(http: httpx.Client, settings: Settings) -> None:
    """Create the marked demo account. Its random password is never shown or stored: nobody
    signs in as the demo account."""
    payload = {
        "email": DEMO_EMAIL,
        "password": secrets.token_urlsafe(32),
        "email_confirm": True,
        "app_metadata": {DEMO_MARK: True},
    }
    try:
        response = http.post(
            f"{settings.supabase_url}/auth/v1/admin/users",
            headers=_admin_headers(settings.supabase_secret_key.get_secret_value()),
            json=payload,
        )
    except httpx.HTTPError as exc:
        raise SeedError(
            f"Creating the demo account did not finish ({type(exc).__name__}). It may exist "
            "now; run the script again: it uses the account only if it carries this script's "
            "mark."
        ) from None
    if response.status_code not in (200, 201):
        raise SeedError(
            f"Creating the demo account failed: HTTP {response.status_code} "
            f"({_error_code(response)}). Nothing else was done."
        )


# ----- checking a demo -----


def _record_problems(demo: AccountDataset) -> list[str]:
    rows_expected = int(json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["clean_rows"])
    problems = []
    if demo.status != "ready" or demo.version_status != "ready":
        problems.append("the dataset or its current version is not ready")
    if demo.version_no != 2 or demo.version_kind != "prepared":
        problems.append(f"the current version is {demo.version_no} ({demo.version_kind}), not 2")
    operations = {s.get("step", {}).get("operation") for s in demo.prep_steps or []}
    if operations != OPERATIONS:
        problems.append(f"version 2's steps are {sorted(map(str, operations))}")
    if demo.row_count != rows_expected:
        problems.append(f"version 2 has {demo.row_count} rows, not {rows_expected}")
    return problems


def _column_problems(database: Database, user_id: UUID, demo: AccountDataset) -> list[str]:
    with database.connection() as conn:
        ref = get_readable_dataset(conn, user_id=user_id, dataset_id=demo.dataset_id)
        columns = list_columns(conn, user_id=user_id, version=ref) if ref is not None else []
        profile = get_business_profile(conn, user_id=user_id, dataset_id=demo.dataset_id)
    problems = _profile_problems(profile)
    names = {c.column_name for c in columns}
    if names != EXPECTED_COLUMNS:
        problems.append(
            f"version 2's columns differ: missing {sorted(EXPECTED_COLUMNS - names)}, "
            f"extra {sorted(names - EXPECTED_COLUMNS)}"
        )
    unconfirmed = [
        c.column_name
        for c in columns
        if c.column_name in COLUMNS and (c.confirmed_role, c.description) != COLUMNS[c.column_name]
    ]
    if unconfirmed:
        problems.append(f"columns without their confirmed role: {unconfirmed}")
    not_derived = [c.column_name for c in columns if c.column_name in DERIVED and not c.is_derived]
    if not_derived:
        problems.append(f"columns not marked as added by Enrich: {not_derived}")
    return problems


def _profile_problems(profile: ProfileText | None) -> list[str]:
    """The profile the AI reads for the demo (the owner's, through the dataset) must be
    PROFILE: its place, currency, sales channels and product categories."""
    if profile is None:
        return ["the demo has no business profile"]
    expected = {
        "country": PROFILE.country,
        "region": PROFILE.region,
        "currency": PROFILE.currency,
        "sales_channels": tuple(PROFILE.sales_channels),
        "product_categories": tuple(PROFILE.product_categories),
    }
    wrong = [name for name, value in expected.items() if getattr(profile, name) != value]
    return [f"the business profile differs in: {', '.join(wrong)}"] if wrong else []


def _file_problems(storage: StorageClient, demo: AccountDataset) -> list[str]:
    if demo.parquet_path is None:
        return ["version 2 has no file path"]
    try:
        meta = pq.read_metadata(io.BytesIO(storage.download(demo.parquet_path)))
    except StorageObjectMissingError:
        return ["version 2's file is missing in Storage"]
    except StorageError:
        raise SeedError(
            "Storage did not answer, so the demo could not be checked; nothing was changed. "
            "Run the script again later."
        ) from None
    problems = []
    if meta.num_rows != demo.row_count:
        problems.append(f"version 2's file has {meta.num_rows} rows, not {demo.row_count}")
    if set(meta.schema.names) != EXPECTED_COLUMNS:
        problems.append("version 2's file does not have the expected columns")
    return problems


def demo_problems(
    database: Database, storage: StorageClient, user_id: UUID, demo: AccountDataset
) -> list[str]:
    """Everything wrong with the seeded demo ([] when it is complete). Read-only: the
    database rows and version 2's file in Storage."""
    return (
        _record_problems(demo)
        + _column_problems(database, user_id, demo)
        + _file_problems(storage, demo)
    )


# ----- seeding -----


def _confirmed(loaded: LoadedDataset) -> tuple[LoadedDataset, list[ColumnUpdate]]:
    """Version 1 with the Appendix A roles and descriptions, and the matching updates."""
    names = [c.column_name for c in loaded.columns]
    if set(names) != set(COLUMNS):
        raise SeedError(f"{UPLOAD_NAME} does not have the Appendix A columns: {names}")
    for c in loaded.columns:
        role = COLUMNS[c.column_name][0]
        if not role_fits_type(role, c.inferred_type):
            raise SeedError(f"The role {role} does not fit column {c.column_name}")
    columns = [
        c.model_copy(
            update={
                "confirmed_role": COLUMNS[c.column_name][0],
                "description": COLUMNS[c.column_name][1],
                "needs_confirmation": False,
            }
        )
        for c in loaded.columns
    ]
    updates = [
        ColumnUpdate(column_name=name, confirmed_role=role, description=text)
        for name, (role, text) in COLUMNS.items()
    ]
    return dataclasses.replace(loaded, columns=columns), updates


def _final_step(
    user_id: UUID, dataset_id: UUID, updates: list[ColumnUpdate]
) -> Callable[[psycopg.Connection, NewPreparedVersion], PreparedVersion | None]:
    """Inside the store's transaction: confirm the roles, insert version 2, rename the dataset
    and set is_demo. Any failure rolls back all of it."""

    def commit(conn: psycopg.Connection, new: NewPreparedVersion) -> PreparedVersion | None:
        lock_seed(conn)
        # Another account's demo stopped the run in decide(); here only a demo that another
        # run of this script finished meanwhile can appear.
        if any(owner == user_id for _, owner in demo_datasets(conn)):
            raise SeedError(
                "A demo dataset appeared while this run was working (another run?). This "
                "run's version 2 was not saved; run the script again to check the demo."
            )
        version = get_owned_dataset(conn, user_id=user_id, dataset_id=dataset_id)
        if version is None:
            return None
        update_columns(conn, user_id=user_id, version=version, updates=updates)
        created = create_prepared_version(conn, user_id=user_id, new=new)
        if created is None:
            return None
        # Flagging is_demo is the one change to a demo row (migration 011): only it runs with
        # the maintenance hatch open.
        with demo_maintenance(conn):
            flagged = set_demo_flag(
                conn,
                user_id=user_id,
                dataset_id=dataset_id,
                version_id=new.version_id,
                name=DATASET_NAME,
            )
        if not flagged:
            raise SeedError("The dataset could not be marked as the demo; nothing was saved.")
        return created

    return commit


def seed(
    settings: Settings, database: Database, storage: StorageClient, user_id: UUID, out: Out
) -> UUID:
    """Versions 1 and 2; returns the dataset id."""
    with database.connection() as conn:
        upsert_profile(conn, user_id=user_id, profile=PROFILE)
    out("Business profile written.")
    data = CSV_PATH.read_bytes()
    registered = store_and_register(
        prepare_upload(UPLOAD_NAME, data, settings),
        user_id=user_id,
        database=database,
        storage=storage,
    )
    dataset_id = registered.dataset_id
    out(f"Version 1 uploaded: dataset {dataset_id} (not visible to guests yet).")
    loaded = load_owned_dataset(
        database=database,
        storage=storage,
        cache=FrameCache(settings.frame_cache_entries),
        user_id=user_id,
        dataset_id=dataset_id,
    )
    loaded, updates = _confirmed(loaded)
    validate_steps(STEPS, loaded.columns, loaded.frame, enrich_settings(settings, loaded.business))
    out_v2, _ = build_output(settings, loaded, STEPS)
    folder = f"datasets/{user_id}/{dataset_id}/versions/"
    try:
        store_version(
            database,
            storage,
            user_id=user_id,
            loaded=loaded,
            out=out_v2,
            commit=_final_step(user_id, dataset_id, updates),
        )
    except MaybeSavedError:
        raise SeedError(
            "The final step's commit could not be confirmed, so version 2 may have been saved. "
            f"Its file was kept (in {folder}). Run the script again: it checks whether the "
            "demo exists and reports what it finds."
        ) from None
    except (SeedError, AppError, VersionChangedError) as exc:
        if isinstance(exc, VersionChangedError):
            detail = "the dataset changed meanwhile"
        else:
            detail = exc.message if isinstance(exc, AppError) else str(exc)
        raise SeedError(
            f"The final step was not saved ({detail}). Version 2's file was removed (if a "
            f"removal failed, it is logged above; look in {folder}). Version 1 of dataset "
            f"{dataset_id} is not visible to guests; the next run deletes it and starts again."
        ) from None
    out(f"Version 2 saved; the dataset is now the demo ({DATASET_NAME}).")
    return dataset_id


def _delete_leftover(
    database: Database, storage: StorageClient, user_id: UUID, d: AccountDataset, out: Out
) -> None:
    with database.connection() as conn:
        paths = delete_dataset(conn, user_id=user_id, dataset_id=d.dataset_id)
    if paths is None:
        raise SeedError(f"The unfinished dataset {d.dataset_id} changed meanwhile; run again.")
    try:
        storage.delete(paths)
    except StorageError:
        out(f"Deleted the unfinished dataset {d.dataset_id}; its files could not be removed.")
        return
    out(f"Deleted the unfinished dataset {d.dataset_id} and its files.")


@dataclass(frozen=True)
class Services:
    settings: Settings
    database: Database
    storage: StorageClient
    http: httpx.Client


def ban_line(account: DemoAccount) -> str:
    """Read-only report (TD-100): a missing ban is a warning, never a stop."""
    if account.banned:
        return "Ban: the demo account is banned in Supabase Auth."
    return (
        "Warning: the demo account is not banned in Supabase Auth, so a session for it could "
        f"still be made. See {BAN_DOC}."
    )


def _dry_run(svc: Services, target: Target, found: Found, decision: Decision, out: Out) -> int:
    if decision.demo is not None and found.account is not None:
        problems = demo_problems(svc.database, svc.storage, found.account.user_id, decision.demo)
        out("Check: " + ("the demo is complete." if not problems else "; ".join(problems)))
    if found.account is not None:
        out(ban_line(found.account))
    out(f"Dry run: nothing was changed. To run it: --confirm-project {target.ref}")
    return 2


def _ensure_account(
    svc: Services, found: Found, decision: Decision, out: Out
) -> tuple[UUID, Decision]:
    if not decision.create_account:
        assert found.account is not None  # noqa: S101 - decide() found it
        return found.account.user_id, decision
    create_account(svc.http, svc.settings)
    found = inspect(svc.database)
    if found.account is None or not found.account.marked or found.account.is_anonymous:
        raise SeedError("The new demo account could not be found with its mark; stopped.")
    out(f"Demo account created: {found.account.user_id}.")
    return found.account.user_id, decide(found)


def run(svc: Services, target: Target, *, confirm: str | None, out: Out) -> int:
    if confirm is not None and confirm != target.ref:
        raise SeedError(
            f"--confirm-project {confirm} does not match this project ({target.ref}); "
            "nothing was done."
        )
    found = inspect(svc.database)
    decision = decide(found)
    for line in describe(found, decision):
        out(line)
    if confirm is None:
        return _dry_run(svc, target, found, decision, out)
    user_id, decision = _ensure_account(svc, found, decision, out)
    for d in decision.leftovers:
        _delete_leftover(svc.database, svc.storage, user_id, d, out)
    if decision.demo is not None:
        dataset_id, state = decision.demo.dataset_id, "already seeded"
    else:
        dataset_id = seed(svc.settings, svc.database, svc.storage, user_id, out)
        state = "seeded"
    found_after = inspect(svc.database)
    after = decide(found_after).demo
    if after is None or after.dataset_id != dataset_id:
        raise SeedError("The demo could not be found after the run; " + REPAIR_HINT)
    problems = demo_problems(svc.database, svc.storage, user_id, after)
    if problems:
        raise SeedError("The demo is not complete: " + "; ".join(problems) + ". " + REPAIR_HINT)
    out(f"The demo is {state} and checked.")
    if found_after.account is not None:
        out(ban_line(found_after.account))
    out(f"DEMO_DATASET_ID={dataset_id}")
    return 0


def _settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        # Field names only: a validation error's text can echo the values, keys included.
        fields = sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
        raise SeedError(f"The settings are incomplete or invalid: {', '.join(fields)}") from None


def connect(settings: Settings) -> Services:
    return Services(
        settings,
        Database(settings),
        StorageClient(settings),
        httpx.Client(timeout=settings.http_timeout_s),
    )


def main(
    argv: list[str] | None = None,
    out: Out = print,
    connect: Callable[[Settings], Services] = connect,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split(".", 1)[0])
    parser.add_argument(
        "--confirm-project",
        metavar="REF",
        help="the project ref the dry run showed; without it nothing is changed",
    )
    args = parser.parse_args(argv)
    svc: Services | None = None
    try:
        settings = _settings()
        target = project_target(settings)
        out(f"Supabase project: {target.ref} ({target.supabase_host})")
        out(f"Database host: {target.database_host}")
        out(f"Demo account: {DEMO_EMAIL}")
        svc = connect(settings)
        return run(svc, target, confirm=args.confirm_project, out=out)
    except SeedError as exc:
        out(f"Stopped: {exc}")
        return 1
    except AppError as exc:  # a database or Storage failure: user-safe messages only
        out(f"Stopped: {exc.message}")
        return 1
    except Exception as exc:  # never swallowed: the traceback follows for the owner
        out(
            f"Stopped by an unexpected {type(exc).__name__}; nothing more was done. "
            "Run the dry run to see the state. " + REPAIR_HINT
        )
        raise
    finally:
        if svc is not None:
            svc.http.close()
            svc.database.close()


if __name__ == "__main__":
    sys.exit(main())
