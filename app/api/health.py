"""Liveness (no external calls) and database health (used by the keep-alive job)."""

from fastapi import APIRouter, Request

from app.db import Database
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
def health_db(request: Request) -> DatabaseHealthResponse:
    database: Database = request.app.state.database
    with database.connection() as conn:
        conn.execute("select 1").fetchone()
    return DatabaseHealthResponse()
