"""The single API error shape (Build Guide Appendix C)."""

from typing import Literal

from pydantic import BaseModel

ErrorCode = Literal[
    "invalid_file",
    "file_too_large",
    "unauthorized",
    "guest_not_allowed",
    "not_found",
    "invalid_parameters",
    "daily_limit",
    "global_limit",
    "rate_limited",
    "question_in_progress",
    "export_changed",
    "dataset_changed",
    "llm_busy",
    "llm_unavailable",
    "service_unavailable",
    "internal_error",
]


class ErrorDetail(BaseModel):
    code: ErrorCode
    message: str
    request_id: str
    retry_after: int | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail
