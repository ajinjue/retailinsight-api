"""Answer ratings: PUT /api/runs/{run_id}/feedback (Phase 6 step 1)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from app.presentation.sanitize import is_hidden

MAX_COMMENT_CHARS = 500  # answer_feedback.comment check (char_length <= 500)


def clean_comment(text: str | None) -> str | None:
    """Hidden characters removed (line breaks kept as one newline), outer spaces trimmed;
    a blank comment is no comment."""
    if text is None:
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    kept = "".join(ch for ch in text if ch == "\n" or not is_hidden(ch)).strip()
    return kept or None


class FeedbackRequest(BaseModel):
    """A thumbs up (1) or down (-1), with an optional comment that replaces the earlier one
    (null or left out: no comment)."""

    model_config = ConfigDict(extra="forbid")

    rating: Literal[-1, 1]
    comment: str | None = None

    @field_validator("rating", mode="before")
    @classmethod
    def _whole_number(cls, value: object) -> object:
        # Only the JSON numbers 1 and -1: not true, "1" or 1.0.
        if type(value) is not int:
            raise ValueError("rating must be 1 or -1")
        return value

    @field_validator("comment")
    @classmethod
    def _comment(cls, value: str | None) -> str | None:
        cleaned = clean_comment(value)
        if cleaned is not None and len(cleaned) > MAX_COMMENT_CHARS:
            raise ValueError(f"comment is longer than {MAX_COMMENT_CHARS} characters")
        return cleaned


class FeedbackResponse(BaseModel):
    rating: Literal[-1, 1]
    comment: str | None
