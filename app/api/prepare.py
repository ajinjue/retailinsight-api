"""Data preparation routes (PRD 10.8, 11.6, FR-12): suggest, preview and apply cleaning and
enrichment steps (Enrich reads the business country and region, resolved offline to holidays
codes; the profile's text itself is never echoed).

Owner-only: guests get 403 on every route (previews included), and a demo dataset or another
user's dataset answers 404, like a missing one. Cleaning is rule-based: no Claude call and no
question count. Preview and suggestions are free; applying counts as one upload of the day,
given back whenever the apply fails without creating a version (a busy server, a Storage or
database failure, a dataset that changed or went away meanwhile, an unexpected error). Unlike
an upload's failed parse (TD-022), nothing is gained by keeping it counted: the same work is
free as a preview. When the commit itself fails, the version is looked up: if it exists (or
the lookup fails) its file is kept and the upload stays counted. Each user runs one of these
requests at a time per process (security review M1).

Applying never changes the base version: the cleaned frame is stored as a new Parquet file
(named by the new version id), then one transaction checks that the base is still current,
inserts the version with its columns and makes it current. If anything fails before the
commit, the new file is removed again.
"""

from __future__ import annotations

import logging
import re
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, status

from app.api.datasets import give_back_upload, require_registered
from app.auth import CurrentUser
from app.auth.verifier import AuthenticatedUser
from app.config import Settings
from app.db import Database
from app.db.repositories.datasets import (
    NewPreparedVersion,
    PreparedVersion,
    VersionChangedError,
    create_prepared_version,
    get_readable_version,
)
from app.errors import (
    DailyLimitError,
    DatasetChangedError,
    InvalidParametersError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.frames import FrameCache, LoadedDataset, load_owned_dataset
from app.ingestion.pipeline import (
    PARQUET_CONTENT_TYPE,
    RETRY_AFTER_S,
    parse_slot,
    to_parquet,
)
from app.preparation.display import Displays
from app.preparation.enrich.place import resolve
from app.preparation.enrich.registry import EnrichSettings
from app.preparation.numbers import currency_rule
from app.preparation.runner import (
    Prepared,
    ordered_steps,
    prepare,
    profile_result,
    suggest_steps,
    type_changes,
    validate_steps,
)
from app.profiling import ProfiledTable
from app.schemas.datasets import ColumnRole, DatasetProfile
from app.schemas.errors import ErrorResponse
from app.schemas.preparation import (
    PrepareApplyResponse,
    PreparePreviewResponse,
    PrepareRequest,
    StepEffect,
    SuggestionsResponse,
)
from app.storage import StorageClient, StorageError, prepared_parquet_key
from app.usage import reserve_upload, utc_today

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/datasets",
    tags=["preparation"],
    responses={422: {"model": ErrorResponse, "description": "Invalid steps"}},
)

# Preview and apply bodies are parsed before the token is verified, so they are capped first
# (app/upload_limit.py). The largest valid body: 200 merges of two 200-character values, four
# lists of 100 column names of 200 characters and 35 constant fills (a 200-character column and
# a 400-character value), every character a 12-byte escape: about 2.2 MB;
# tests/test_prepare_api.py checks that it fits.
PREPARE_PATH = re.compile(r"/api/datasets/[^/]+/prepare/(?:preview|apply)")
MAX_PREPARE_BODY = 3 * 1024 * 1024
BUSY_MESSAGE = "Another file is being processed. Please try again in a few seconds."
MAYBE_SAVED_MESSAGE = (
    "The new version may have been saved, but the server could not confirm it. Reload the "
    "dataset to check before applying again."
)
NOTHING_TO_CHANGE = "These steps change nothing in this version, so no new version was made."
_busy_users: set[UUID] = set()
_busy_lock = threading.Lock()


class _MaybeSavedError(ServiceUnavailableError):
    """The commit failed but the version exists, or could not be checked: its file is kept
    and the upload stays counted."""


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


_RESPONSES: dict[int | str, dict[str, Any]] = {
    403: _error("Guests may not prepare data"),
    404: _error("Missing, demo, or not the user's dataset"),
    409: _error("The dataset's current version is not base_version_id"),
}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


def _storage(request: Request) -> StorageClient:
    storage: StorageClient = request.app.state.storage
    return storage


def _cache(request: Request) -> FrameCache:
    cache: FrameCache = request.app.state.frame_cache
    return cache


def _load(request: Request, user: AuthenticatedUser, dataset_id: UUID) -> LoadedDataset:
    return load_owned_dataset(
        database=_database(request),
        storage=_storage(request),
        cache=_cache(request),
        user_id=user.id,
        dataset_id=dataset_id,
    )


def _base_profile(loaded: LoadedDataset) -> DatasetProfile:
    if loaded.version.profile_json is None:  # pragma: no cover - ready versions have one
        raise NotFoundError
    return DatasetProfile.model_validate(loaded.version.profile_json)


def _enrich_settings(request: Request, loaded: LoadedDataset) -> EnrichSettings:
    business = loaded.business
    settings = _settings(request)
    return EnrichSettings(
        resolution=resolve(business.country, business.region),
        locale=business.locale,
        max_columns=settings.max_columns,
        max_cells=settings.max_cells,
        currency=business.currency,
    )


def _checked(
    request: Request, user: AuthenticatedUser, dataset_id: UUID, body: PrepareRequest
) -> LoadedDataset:
    """The user's own current version, if it is the request's base and the steps fit it
    (enrichment steps: the date column, the business place and the column caps, so nothing
    fails halfway)."""
    require_registered(user)
    loaded = _load(request, user, dataset_id)
    if loaded.version.version_id != body.base_version_id:
        raise DatasetChangedError
    validate_steps(body.steps, loaded.columns, loaded.frame, _enrich_settings(request, loaded))
    return loaded


def _displays(loaded: LoadedDataset) -> Displays:
    return Displays(loaded.columns, loaded.business.locale, loaded.business.currency)


def _prepared(request: Request, loaded: LoadedDataset, body: PrepareRequest) -> Prepared:
    rule = currency_rule(loaded.business.currency, loaded.business.locale)
    return prepare(
        loaded.frame, body.steps, rule, loaded.columns, _enrich_settings(request, loaded)
    )


def _run(
    request: Request, loaded: LoadedDataset, body: PrepareRequest
) -> tuple[ProfiledTable, Prepared]:
    with parse_slot(BUSY_MESSAGE):
        prepared = _prepared(request, loaded, body)
        profiled = profile_result(prepared.frame, _base_profile(loaded), prepared.derived_types())
    return profiled, prepared


def _run_to_parquet(
    request: Request, loaded: LoadedDataset, body: PrepareRequest
) -> tuple[ProfiledTable, Prepared, bytes]:
    """As _run, with the Parquet conversion inside the same slot (as an upload's)."""
    with parse_slot(BUSY_MESSAGE):
        prepared = _prepared(request, loaded, body)
        if prepared.changes_nothing():
            raise InvalidParametersError(NOTHING_TO_CHANGE)
        profiled = profile_result(prepared.frame, _base_profile(loaded), prepared.derived_types())
        parquet = to_parquet(profiled)
    return profiled, prepared, parquet


@contextmanager
def _one_per_user(user_id: UUID) -> Iterator[None]:
    """One heavy preparation request per user at a time in this process (security review M1):
    a user cannot hold the shared parse slot with parallel previews. Across instances this is
    TD-019 (no per-user rate limit)."""
    with _busy_lock:
        if user_id in _busy_users:
            raise ServiceUnavailableError(
                "Your previous request on this data is still running. Please try again in a few "
                "seconds.",
                retry_after=RETRY_AFTER_S,
                headers={"Retry-After": str(RETRY_AFTER_S)},
            )
        _busy_users.add(user_id)
    try:
        yield
    finally:
        with _busy_lock:
            _busy_users.discard(user_id)


@router.get("/{dataset_id}/prepare/suggestions", responses=_RESPONSES)
def get_suggestions(user: CurrentUser, request: Request, dataset_id: UUID) -> SuggestionsResponse:
    require_registered(user)
    with _one_per_user(user.id):
        loaded = _load(request, user, dataset_id)
        rule = currency_rule(loaded.business.currency, loaded.business.locale)
        with parse_slot(BUSY_MESSAGE):
            steps = suggest_steps(
                loaded.frame,
                _base_profile(loaded),
                loaded.columns,
                rule,
                _enrich_settings(request, loaded),
            )
    return SuggestionsResponse(
        dataset_id=loaded.version.dataset_id,
        version_id=loaded.version.version_id,
        version_no=loaded.version.version_no,
        steps=[_displays(loaded).suggestion(s) for s in steps],
    )


@router.post("/{dataset_id}/prepare/preview", responses=_RESPONSES)
def preview_steps(
    user: CurrentUser, request: Request, dataset_id: UUID, body: PrepareRequest
) -> PreparePreviewResponse:
    require_registered(user)
    with _one_per_user(user.id):
        loaded = _checked(request, user, dataset_id, body)
        profiled, prepared = _run(request, loaded, body)
    effects = prepared.effects
    base = _base_profile(loaded)
    after = profiled.profile
    return PreparePreviewResponse(
        dataset_id=loaded.version.dataset_id,
        base_version_id=loaded.version.version_id,
        base_version_no=loaded.version.version_no,
        rows_before=base.row_count,
        rows_after=after.row_count,
        failed_values=sum(e.failed_values for e in effects),
        steps=[_displays(loaded).effect(e) for e in effects],
        type_changes=type_changes(base, after),
        warnings_before=len(base.warnings),
        warnings_after=len(after.warnings),
        warnings=after.warnings,
        derived=prepared.refreshed,
    )


def _reserve(database: Database, settings: Settings, user_id: UUID, day: date) -> None:
    with database.connection() as conn:
        reserved = reserve_upload(conn, user_id=user_id, day=day, limit=settings.daily_uploads)
    if reserved is None:
        raise DailyLimitError(
            f"You've reached today's upload limit ({settings.daily_uploads}); applying cleaning "
            "steps counts as an upload. It resets at midnight UTC."
        )


def _remove_file(storage: StorageClient, key: str) -> None:
    try:
        storage.delete([key])
    except StorageError:
        # The apply has already failed; its error is what the client gets. The leftover file
        # is logged for clean-up (docs/tech-debt.md TD-021).
        logger.exception("could not remove the file of a failed preparation")


def _saved(database: Database, user_id: UUID, version_id: UUID) -> bool | None:
    """After a failed commit: whether the version exists (None when that cannot be checked)."""
    try:
        with database.connection() as conn:
            return get_readable_version(conn, user_id=user_id, version_id=version_id) is not None
    except Exception:
        logger.exception("could not check whether a prepared version was saved")
        return None


def _prep_steps(body: PrepareRequest, effects: list[StepEffect]) -> list[dict[str, Any]]:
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
        for step, effect in zip(ordered_steps(body.steps), effects, strict=True)
    ]


@dataclass(frozen=True)
class _Output:
    """What an apply stores: the profiled frame, its Parquet file, the steps with their counts
    and every derived column's derivation."""

    profiled: ProfiledTable
    parquet: bytes
    prep_steps: list[dict[str, Any]]
    derived: dict[str, dict[str, Any]]
    roles: dict[str, ColumnRole]


def _store(
    request: Request, user: AuthenticatedUser, loaded: LoadedDataset, out: _Output
) -> tuple[UUID, PreparedVersion]:
    """Store the file, then the version in one transaction. The file is removed again when the
    transaction failed before its commit; when the commit itself failed, the version may exist
    and point at the file, so the file is kept (logged for clean-up, TD-021)."""
    version_id = uuid.uuid4()
    key = prepared_parquet_key(user.id, loaded.version.dataset_id, version_id)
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
        _storage(request).upload(key, out.parquet, PARQUET_CONTENT_TYPE)  # a timeout may still land
        with _database(request).connection() as conn:
            created = create_prepared_version(conn, user_id=user.id, new=new)
            committing = True  # leaving the block commits
    except BaseException as exc:
        if committing and _saved(_database(request), user.id, version_id) is not False:
            logger.warning("a prepared version's commit failed; its file is kept (TD-021)")
            raise _MaybeSavedError(MAYBE_SAVED_MESSAGE) from exc
        _remove_file(_storage(request), key)
        raise
    if created is None:
        _remove_file(_storage(request), key)
        raise NotFoundError
    return version_id, created


@router.post(
    "/{dataset_id}/prepare/apply",
    status_code=status.HTTP_201_CREATED,
    responses=_RESPONSES | {429: _error("Daily upload limit reached")},
)
def apply_steps(
    user: CurrentUser, request: Request, dataset_id: UUID, body: PrepareRequest
) -> PrepareApplyResponse:
    require_registered(user)
    with _one_per_user(user.id):
        loaded = _checked(request, user, dataset_id, body)  # 403, 404, 409, 422: not counted
        settings, database = _settings(request), _database(request)
        day = utc_today()
        _reserve(database, settings, user.id, day)
        try:
            profiled, prepared, parquet = _run_to_parquet(request, loaded, body)
            effects = prepared.effects
            out = _Output(
                profiled,
                parquet,
                _prep_steps(body, effects),
                prepared.derivations,
                prepared.derived_roles(),
            )
            version_id, created = _store(request, user, loaded, out)
        except _MaybeSavedError:
            raise  # the version exists or may exist: the upload stays counted
        except Exception as exc:  # no version was created
            give_back_upload(database, user.id, day, exc)
            if isinstance(exc, VersionChangedError):
                raise DatasetChangedError from exc
            raise
    return PrepareApplyResponse(
        dataset_id=loaded.version.dataset_id,
        version_id=version_id,
        version_no=created.version_no,
        parent_version_id=loaded.version.version_id,
        steps=[
            _displays(loaded).effect(e).model_copy(update={"examples": [], "example_columns": []})
            for e in effects
        ],
        profile=profiled.profile,
        columns=created.columns,
        derived=prepared.refreshed,
    )
