"""Saved insights: POST /api/insights, PATCH and DELETE /api/insights/{id} (FR-21, step 6.2).

The website lists insights by reading public.saved_insights through Supabase (select policy
ins_select: own rows only), so there is no GET here.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.presentation.sanitize import is_hidden
from app.schemas.feedback import clean_comment

MAX_TITLE_CHARS = 120  # saved_insights.title check (char_length between 1 and 120)
MAX_NOTE_CHARS = 1000  # saved_insights.note check (char_length <= 1000)
_SPACES = re.compile(r"\s+")


def clean_title(text: str) -> str:
    """One line: hidden characters removed, any run of white space (line breaks included)
    as one space, outer spaces trimmed."""
    kept = "".join(ch for ch in text if ch in "\n\r\t" or not is_hidden(ch))
    return _SPACES.sub(" ", kept).strip()


def _title(value: str) -> str:
    cleaned = clean_title(value)
    if not cleaned:
        raise ValueError("title must not be empty")
    if len(cleaned) > MAX_TITLE_CHARS:
        raise ValueError(f"title is longer than {MAX_TITLE_CHARS} characters")
    return cleaned


def _note(value: str | None) -> str | None:
    cleaned = clean_comment(value)
    if cleaned is not None and len(cleaned) > MAX_NOTE_CHARS:
        raise ValueError(f"note is longer than {MAX_NOTE_CHARS} characters")
    return cleaned


class CreateInsightRequest(BaseModel):
    """Save one of the user's answers as an insight. Saving an answer that is already saved
    returns that insight unchanged (200); edit it with PATCH."""

    model_config = ConfigDict(extra="forbid")

    analysis_run_id: UUID
    title: str
    note: str | None = None

    @field_validator("title")
    @classmethod
    def _check_title(cls, value: str) -> str:
        return _title(value)

    @field_validator("note")
    @classmethod
    def _check_note(cls, value: str | None) -> str | None:
        return _note(value)


class UpdateInsightRequest(BaseModel):
    """Change the title, the note (null or blank clears it) or pinned; at least one field.
    A field left out stays as it is."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    note: str | None = None
    pinned: bool | None = None

    @field_validator("title")
    @classmethod
    def _check_title(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("title cannot be null; leave it out to keep it")
        return _title(value)

    @field_validator("note")
    @classmethod
    def _check_note(cls, value: str | None) -> str | None:
        return _note(value)

    @field_validator("pinned", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any) -> Any:
        if type(value) is not bool:  # only JSON true or false, not 1 or "true"
            raise ValueError("pinned must be true or false")
        return value

    @model_validator(mode="after")
    def _something(self) -> UpdateInsightRequest:
        if not self.model_fields_set:
            raise ValueError("give at least one of title, note or pinned")
        return self


class InsightResponse(BaseModel):
    """A saved insight. analysis_run_id and conversation_id are null once its conversation
    was deleted (the insight keeps its own copy of the answer, TD-047)."""

    id: UUID
    analysis_run_id: UUID | None
    conversation_id: UUID | None
    # Set on every insight the API writes; null only on a row older than migration 007's
    # backfill (none exist), until the contract step makes it NOT NULL (TD-047).
    dataset_id: UUID | None
    title: str
    note: str | None
    pinned: bool
    created_at: datetime
