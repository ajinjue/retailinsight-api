"""Liveness (no external calls) and database health (used by the keep-alive job)."""

from fastapi import APIRouter, Request

from app.db.probe import DatabaseProbe
from app.errors import ServiceUnavailableError
from app.schemas.errors import ErrorResponse
from app.schemas.health import DatabaseHealthResponse, HealthResponse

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
