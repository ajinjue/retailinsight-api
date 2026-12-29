"""Application errors and the handlers that turn every failure into the Appendix C shape.

No handler ever puts a stack trace, exception text or internal identifier in a response;
details go to the logs, linked by request_id.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.observability import current_request_id
from app.schemas.errors import ErrorCode, ErrorDetail, ErrorResponse

logger = logging.getLogger(__name__)

RETRY_AFTER_STATUSES = frozenset({429, 503})  # statuses that may carry a Retry-After header


class AppError(Exception):
    """An expected failure with a stable code and a user-safe message."""

    status_code: int = 500
    code: ErrorCode = "internal_error"
    message: str = "Something went wrong. Please try again."
    # A Claude request was sent before this failure and may have been billed although no
    # reply came back (a read timeout or a dropped connection): such a question keeps its
    # count (TD-066).
    possibly_billed: bool = False

    def __init__(
        self,
        message: str | None = None,
        *,
        retry_after: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.message = message or self.message
        self.retry_after = retry_after
        self.headers = headers or {}
        super().__init__(self.message)


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"
    message = "Sign in again to continue."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message, headers={"WWW-Authenticate": "Bearer"})


class ServiceUnavailableError(AppError):
    """A dependency (database, Supabase JWKS) is unreachable or too slow."""

    status_code = 503
    code = "service_unavailable"
    message = "The service is temporarily unavailable. Please try again shortly."


class InvalidFileError(AppError):
    """Wrong type, corrupted, empty, macro-enabled or too many columns or cells."""

    status_code = 400
    code = "invalid_file"
    message = "We couldn't read this file."


class FileTooLargeError(AppError):
    """Size or row limit exceeded."""

    status_code = 413
    code = "file_too_large"
    message = "The file is too large."


class GuestNotAllowedError(AppError):
    status_code = 403
    code = "guest_not_allowed"
    message = "Guests can explore the sample dataset. Create a free account to use this feature."


class NotFoundError(AppError):
    """Missing or not owned: the response never reveals which."""

    status_code = 404
    code = "not_found"
    message = "Not found."


class InvalidParametersError(AppError):
    status_code = 422
    code = "invalid_parameters"
    message = "Invalid request."


class DailyLimitError(AppError):
    status_code = 429
    code = "daily_limit"
    message = "You've reached today's limit. It resets at midnight UTC."


class GlobalLimitError(AppError):
    """The demo's daily question cap across all users (PRD 14)."""

    status_code = 429
    code = "global_limit"
    message = "The demo is busy today. Please come back tomorrow (it resets at midnight UTC)."


class RateLimitedError(AppError):
    """Too many requests from one user (TD-019, security review step 7.4 B-M3): a per-minute
    bucket, or a daily cap on created rows (then the message says which)."""

    status_code = 429
    code = "rate_limited"
    message = "Too many requests. Please wait a moment and try again."


class QuestionInProgressError(AppError):
    """The same question (client_message_id) is still being answered."""

    status_code = 409
    code = "question_in_progress"
    message = "This question is still being answered. Send it again in a moment to get the answer."

    def __init__(self, message: str | None = None, *, retry_after: int = 5) -> None:
        super().__init__(message, retry_after=retry_after)


class ExportChangedError(AppError):
    """A capped answer's full table could not be rebuilt as it was shown (the tool, the
    column types or the profile's time zone changed since): never a different table."""

    status_code = 409
    code = "export_changed"
    message = (
        "This answer's data has changed since it was given. Ask the question again to export"
        " the full table."
    )


class DatasetChangedError(AppError):
    """The dataset's current version is no longer the one the cleaning steps were chosen for
    (another cleaning was applied since): the steps are not applied."""

    status_code = 409
    code = "dataset_changed"
    message = "This dataset changed since your preview. Preview the steps again."


class LlmBusyError(AppError):
    """Anthropic rate limit or overload after the SDK's retries (carries retry_after)."""

    status_code = 503
    code = "llm_busy"
    message = "The AI analyst is busy right now. Your question is saved; please try again soon."


class LlmUnavailableError(AppError):
    """Anthropic outage, timeout, connection failure or a request the API refused."""

    status_code = 503
    code = "llm_unavailable"
    message = "The AI analyst is temporarily unavailable. Please try again shortly."


def error_response(
    status_code: int,
    code: ErrorCode,
    message: str,
    *,
    retry_after: int | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """The Appendix C body. A 429 or 503 with retry_after also sends it as a Retry-After header
    (TD-098), unless the caller set one: clients that read only the header wait as told.
    Retry-After is not defined for other statuses (409 question_in_progress keeps it in the body
    only)."""
    if (
        retry_after is not None
        and status_code in RETRY_AFTER_STATUSES
        and not any(name.lower() == "retry-after" for name in headers or {})
    ):
        headers = {**(headers or {}), "Retry-After": str(retry_after)}
    body = ErrorResponse(
        error=ErrorDetail(
            code=code, message=message, request_id=current_request_id(), retry_after=retry_after
        )
    )
    return JSONResponse(status_code=status_code, content=body.model_dump(), headers=headers)


def _app_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)  # noqa: S101 - registered only for AppError
    return error_response(
        exc.status_code, exc.code, exc.message, retry_after=exc.retry_after, headers=exc.headers
    )


def _validation_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101 - registered only for this type
    # Field locations only: input values may contain anything and are never echoed.
    # Locations can hold client-chosen keys, so they are shortened and capped.
    fields = sorted(
        {".".join(str(p)[:40] for p in err.get("loc", ())[:3]) for err in exc.errors()}
    )[:5]
    message = "Invalid request" + (f": check {', '.join(fields)}." if fields else ".")
    return error_response(422, "invalid_parameters", message)


# Client errors raised by Starlette or FastAPI themselves (for example a malformed multipart
# body); the exception's detail is never echoed.
_CLIENT_ERRORS: dict[int, tuple[ErrorCode, str]] = {
    400: ("invalid_parameters", "Invalid request."),
    413: ("file_too_large", "The file is too large."),
    429: ("daily_limit", "Too many requests. Please try again later."),
}


def _http_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101 - registered only for this type
    if exc.status_code in (404, 405):
        return error_response(404, "not_found", "Not found.")
    if exc.status_code == 401:
        return error_response(401, "unauthorized", UnauthorizedError.message)
    if exc.status_code in _CLIENT_ERRORS:
        code, message = _CLIENT_ERRORS[exc.status_code]
        return error_response(exc.status_code, code, message, headers=dict(exc.headers or {}))
    logger.warning("unmapped HTTP error status %s", exc.status_code)
    return error_response(500, "internal_error", AppError.message)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
