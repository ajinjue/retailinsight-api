"""FastAPI routers."""

from typing import Any

from app.schemas.errors import ErrorResponse

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing, invalid or expired token"},
    503: {"model": ErrorResponse, "description": "A dependency is temporarily unavailable"},
    500: {"model": ErrorResponse, "description": "Unexpected failure"},
}
