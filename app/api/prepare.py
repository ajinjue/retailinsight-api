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
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, status

from app.api.datasets import give_back_upload, require_registered
from app.auth import CurrentUser
from app.auth.verifier import AuthenticatedUser
from app.config import Settings
from app.db import Database
from app.db.repositories.datasets import VersionChangedError, next_version_no
from app.errors import (
    DailyLimitError,
    DatasetChangedError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.frames import FrameCache, LoadedDataset, load_owned_dataset
from app.ingestion.pipeline import parse_slot
from app.preparation.display import Displays
from app.preparation.numbers import currency_rule
from app.preparation.runner import (
    Prepared,
    profile_result,
    suggest_steps,
    type_changes,
    validate_steps,
)
from app.preparation.service import (
    BUSY_MESSAGE,
    MaybeSavedError,
    base_profile,
    build_output,
    enrich_settings,
    run_steps,
    store_version,
)
from app.profiling import ProfiledTable
from app.schemas.errors import ErrorResponse
from app.schemas.preparation import (
    PrepareApplyResponse,
    PreparePreviewResponse,
    PrepareRequest,
    SuggestionsResponse,
)
from app.storage import StorageClient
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
_busy_users: set[UUID] = set()
_busy_lock = threading.Lock()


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
    validate_steps(
        body.steps,
        loaded.columns,
        loaded.frame,
        enrich_settings(_settings(request), loaded.business),
    )
    return loaded


def _displays(loaded: LoadedDataset) -> Displays:
    return Displays(loaded.columns, loaded.business.locale, loaded.business.currency)


def _run(
    request: Request, loaded: LoadedDataset, body: PrepareRequest
) -> tuple[ProfiledTable, Prepared]:
    settings = _settings(request)
    with parse_slot(BUSY_MESSAGE, settings):
        prepared = run_steps(settings, loaded, body.steps)
        profiled = profile_result(prepared.frame, base_profile(loaded), prepared.derived_types())
    return profiled, prepared


@contextmanager
def _one_per_user(user_id: UUID, settings: Settings) -> Iterator[None]:
    """One heavy preparation request per user at a time in this process (security review M1):
    a user cannot hold the shared parse slot with parallel previews. Across instances this is
    TD-019 (no per-user rate limit)."""
    with _busy_lock:
        if user_id in _busy_users:
            raise ServiceUnavailableError(
                "Your previous request on this data is still running. Please try again in a few "
                "seconds.",
                retry_after=settings.parse_retry_after_s,
                headers={"Retry-After": str(settings.parse_retry_after_s)},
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
    with _one_per_user(user.id, _settings(request)):
        loaded = _load(request, user, dataset_id)
        rule = currency_rule(loaded.business.currency, loaded.business.locale)
        with parse_slot(BUSY_MESSAGE, _settings(request)):
            steps = suggest_steps(
                loaded.frame,
                base_profile(loaded),
                loaded.columns,
                rule,
                enrich_settings(_settings(request), loaded.business),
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
    with _one_per_user(user.id, _settings(request)):
        loaded = _checked(request, user, dataset_id, body)
        profiled, prepared = _run(request, loaded, body)
    with _database(request).connection() as conn:
        next_no = next_version_no(conn, user_id=user.id, version=loaded.version)
    if next_no is None:  # deleted while the steps ran
        raise NotFoundError
    effects = prepared.effects
    base = base_profile(loaded)
    after = profiled.profile
    return PreparePreviewResponse(
        dataset_id=loaded.version.dataset_id,
        base_version_id=loaded.version.version_id,
        base_version_no=loaded.version.version_no,
        next_version_no=next_no,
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


@router.post(
    "/{dataset_id}/prepare/apply",
    status_code=status.HTTP_201_CREATED,
    responses=_RESPONSES | {429: _error("Daily upload limit reached")},
)
def apply_steps(
    user: CurrentUser, request: Request, dataset_id: UUID, body: PrepareRequest
) -> PrepareApplyResponse:
    require_registered(user)
    with _one_per_user(user.id, _settings(request)):
        loaded = _checked(request, user, dataset_id, body)  # 403, 404, 409, 422: not counted
        settings, database = _settings(request), _database(request)
        day = utc_today()
        _reserve(database, settings, user.id, day)
        try:
            out, prepared = build_output(settings, loaded, body.steps)
            profiled, effects = out.profiled, prepared.effects
            version_id, created = store_version(
                database, _storage(request), user_id=user.id, loaded=loaded, out=out
            )
        except MaybeSavedError:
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
