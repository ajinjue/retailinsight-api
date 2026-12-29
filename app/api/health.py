"""Liveness (no external calls), database health (used by the keep-alive job) and the guest
purge's health (watched by an uptime monitor, TD-102)."""

from fastapi import APIRouter, Request

from app.db.probe import DatabaseProbe, PurgeProbe
from app.errors import ServiceUnavailableError
from app.schemas.errors import ErrorResponse
from app.schemas.health import DatabaseHealthResponse, HealthResponse, PurgeHealthResponse

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> HealthResponse:
    return HealthResponse()


@router.get(
    "/health/db",
    responses={503: {"model": ErrorResponse, "description": "Database unavailable or slow"}},
)
async def health_db(request: Request) -> DatabaseHealthResponse:
    # Async: cached and in-flight answers never wait for a thread; the probe runs its own
    # short-lived connection in a worker thread, never through the shared pool (TD-018).
    probe: DatabaseProbe = request.app.state.database_probe
    if not await probe.is_healthy():
        raise ServiceUnavailableError
    return DatabaseHealthResponse()


@router.get(
    "/health/purge",
    responses={503: {"model": ErrorResponse, "description": "Guest purge failing or overdue"}},
)
async def health_purge(request: Request) -> PurgeHealthResponse:
    # Public: answers only ok or 503, never counts or ids; at most one database check a minute.
    probe: PurgeProbe = request.app.state.purge_probe
    if not await probe.is_healthy():
        raise ServiceUnavailableError
    return PurgeHealthResponse()


# Free uptime monitors often send HEAD: the same check, outside the schema (one operation id).
router.add_api_route("/health/purge", health_purge, methods=["HEAD"], include_in_schema=False)
