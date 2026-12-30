"""Applying preparation steps outside a request: run the steps on a loaded version, then store
the result as a new version (PRD 10.8). The prepare routes (app/api/prepare.py) and the demo
seed script (scripts/seed_demo.py) share this code, so the demo's version 2 is made exactly as a
user's Enrich apply.

Storing: the new Parquet file is uploaded first (named by the new version id), then one
transaction inserts the version. The file is removed again when the transaction failed before
its commit, or when the commit failed and a lookup proves the version does not exist. When the
commit failed and the version exists, or the lookup itself fails, the file is kept (logged for
clean-up, TD-021) and MaybeSavedError is raised.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from app.config import Settings
from app.db import Database
from app.db.repositories.business_profiles import BusinessSettings
from app.db.repositories.datasets import (
    NewPreparedVersion,
    PreparedVersion,
    create_prepared_version,
    get_readable_version,
)
from app.errors import InvalidParametersError, NotFoundError, ServiceUnavailableError
from app.frames import LoadedDataset
from app.ingestion.pipeline import PARQUET_CONTENT_TYPE, parse_slot, to_parquet
from app.preparation.enrich.place import resolve
from app.preparation.enrich.registry import EnrichSettings
from app.preparation.numbers import currency_rule
from app.preparation.runner import Prepared, ordered_steps, prepare, profile_result
from app.profiling import ProfiledTable
from app.schemas.datasets import ColumnRole, DatasetProfile
from app.schemas.preparation import PrepStep, StepEffect
from app.storage import StorageClient, StorageError, prepared_parquet_key

logger = logging.getLogger(__name__)

BUSY_MESSAGE = "Another file is being processed. Please try again in a few seconds."
MAYBE_SAVED_MESSAGE = (
    "The new version may have been saved, but the server could not confirm it. Reload the "
    "dataset to check before applying again."
)
NOTHING_TO_CHANGE = "These steps change nothing in this version, so no new version was made."

# Inserts the new version inside the store's transaction: None when the dataset is not the
# user's own (non-demo) dataset. The default is create_prepared_version.
CommitVersion = Callable[[psycopg.Connection, NewPreparedVersion], PreparedVersion | None]


class MaybeSavedError(ServiceUnavailableError):
    """The commit failed but the version exists, or could not be checked: its file is kept
    and the upload stays counted."""


def base_profile(loaded: LoadedDataset) -> DatasetProfile:
    if loaded.version.profile_json is None:  # pragma: no cover - ready versions have one
        raise NotFoundError
    return DatasetProfile.model_validate(loaded.version.profile_json)


def enrich_settings(settings: Settings, business: BusinessSettings) -> EnrichSettings:
    return EnrichSettings(
        resolution=resolve(business.country, business.region),
        locale=business.locale,
        max_columns=settings.max_columns,
        max_cells=settings.max_cells,
        currency=business.currency,
    )


def run_steps(settings: Settings, loaded: LoadedDataset, steps: list[PrepStep]) -> Prepared:
    rule = currency_rule(loaded.business.currency, loaded.business.locale)
    return prepare(
        loaded.frame, steps, rule, loaded.columns, enrich_settings(settings, loaded.business)
    )


def run_to_parquet(
    settings: Settings, loaded: LoadedDataset, steps: list[PrepStep]
) -> tuple[ProfiledTable, Prepared, bytes]:
    """Run the steps, profile the result and convert it to Parquet, inside the shared parse
    slot (as an upload's)."""
    with parse_slot(BUSY_MESSAGE, settings):
        prepared = run_steps(settings, loaded, steps)
        if prepared.changes_nothing():
            raise InvalidParametersError(NOTHING_TO_CHANGE)
        profiled = profile_result(prepared.frame, base_profile(loaded), prepared.derived_types())
        parquet = to_parquet(profiled)
    return profiled, prepared, parquet


def prep_steps(steps: list[PrepStep], effects: list[StepEffect]) -> list[dict[str, Any]]:
    """The applied steps with their counts, for prep_steps_json (no example values)."""
    return [
        {
            "step": step.model_dump(mode="json"),
            # No data values: examples, a fill's value (the step keeps a typed constant) and
            # display strings stay out (security review L2).
            "effect": effect.model_dump(
                mode="json",
                exclude={
                    "examples": True,
                    "example_columns": True,
                    "fill": {"fill_value", "fill_display"},
                    "drop": {"sales_removed_display", "sales_share_display"},
                    "calendar": {"holidays", "notes"},
                    # Equal-group limits are values of the user's column (security review of
                    # feat/enrich-money, L2); the derivation keeps them for re-deriving.
                    "bands": {"limits", "limits_display", "bands", "notes"},
                    "money": {"notes"},
                },
            ),
        }
        for step, effect in zip(ordered_steps(steps), effects, strict=True)
    ]


@dataclass(frozen=True)
class Output:
    """What an apply stores: the profiled frame, its Parquet file, the steps with their counts
    and every derived column's derivation."""

    profiled: ProfiledTable
    parquet: bytes
    prep_steps: list[dict[str, Any]]
    derived: dict[str, dict[str, Any]]
    roles: dict[str, ColumnRole]


def build_output(
    settings: Settings, loaded: LoadedDataset, steps: list[PrepStep]
) -> tuple[Output, Prepared]:
    profiled, prepared, parquet = run_to_parquet(settings, loaded, steps)
    out = Output(
        profiled,
        parquet,
        prep_steps(steps, prepared.effects),
        prepared.derivations,
        prepared.derived_roles(),
    )
    return out, prepared


def remove_file(storage: StorageClient, key: str) -> None:
    try:
        storage.delete([key])
    except StorageError:
        # The apply has already failed; its error is what the client gets. The leftover file
        # is logged for clean-up (docs/tech-debt.md TD-021).
        logger.exception("could not remove the file of a failed preparation")


def was_saved(database: Database, user_id: UUID, version_id: UUID) -> bool | None:
    """After a failed commit: whether the version exists (None when that cannot be checked)."""
    try:
        with database.connection() as conn:
            return get_readable_version(conn, user_id=user_id, version_id=version_id) is not None
    except Exception:
        logger.exception("could not check whether a prepared version was saved")
        return None


def store_version(
    database: Database,
    storage: StorageClient,
    *,
    user_id: UUID,
    loaded: LoadedDataset,
    out: Output,
    commit: CommitVersion | None = None,
) -> tuple[UUID, PreparedVersion]:
    """Store the file, then the version in one transaction. The file is removed again when the
    transaction failed before its commit; when the commit itself failed, the version may exist
    and point at the file, so the file is kept (logged for clean-up, TD-021)."""
    version_id = uuid.uuid4()
    key = prepared_parquet_key(user_id, loaded.version.dataset_id, version_id)
    new = NewPreparedVersion(
        version_id=version_id,
        base=loaded.version,
        parquet_path=key,
        file_size_bytes=len(out.parquet),
        profile=out.profiled.profile,
        prep_steps=out.prep_steps,
        derived=out.derived,
        roles=out.roles,
    )
    committing = False
    try:
        storage.upload(key, out.parquet, PARQUET_CONTENT_TYPE)  # a timeout may still land
        with database.connection() as conn:
            if commit is None:
                created = create_prepared_version(conn, user_id=user_id, new=new)
            else:
                created = commit(conn, new)
            committing = True  # leaving the block commits
    except BaseException as exc:
        if committing and was_saved(database, user_id, version_id) is not False:
            logger.warning("a prepared version's commit failed; its file is kept (TD-021)")
            raise MaybeSavedError(MAYBE_SAVED_MESSAGE) from exc
        remove_file(storage, key)
        raise
    if created is None:
        remove_file(storage, key)
        raise NotFoundError
    return version_id, created
