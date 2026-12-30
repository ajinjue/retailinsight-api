"""Conversations, questions and answers (PRD 11.6), including the streaming events.

QuestionResponse is also what messages.answer_json stores for the assistant message, so
Lovable can show a reopened conversation by reading the table directly; schema_version tells
it which shape it has. The live response and a replay of a repeated client_message_id are the
same object.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, RootModel, StringConstraints

from app.presentation.answer import ExplanationSource, StructuredAnswer
from app.schemas.analysis import PresentedResult
from app.schemas.errors import ErrorDetail

ANSWER_SCHEMA_VERSION: Literal[1] = 1
QUESTION_CHARS = 1000  # also app/ai/context.QUESTION: the routing call sees the whole question
TABLE_ROWS = 50  # display-table rows and result.data list items kept in an answer

# app/presentation/CLAUDE.md: never stream AI text, only these stage names.
Stage = Literal["understanding", "choosing", "validating", "calculating", "explaining", "checking"]


# The conversations.title check: 1 to 200 characters, after trimming.
ConversationTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]


class CreateConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: UUID
    title: ConversationTitle = "New conversation"


class UpdateConversationRequest(BaseModel):
    """PATCH /api/conversations/{id}: rename (the same title rules as creating one)."""

    model_config = ConfigDict(extra="forbid")

    title: ConversationTitle


class ConversationResponse(BaseModel):
    id: UUID
    dataset_id: UUID
    title: str
    created_at: datetime


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=QUESTION_CHARS)
    ]
    client_message_id: UUID


class Clarification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str
    options: list[str] = []


class Unsupported(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: str
    missing_fields: list[str] = []
    suggested_alternative: str = ""


class QuestionResponse(BaseModel):
    """One answer: exactly one of answer, clarification or unsupported is set (by kind)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = ANSWER_SCHEMA_VERSION
    kind: Literal["answer", "clarification", "unsupported"]
    conversation_id: UUID
    user_message_id: UUID
    message_id: UUID
    analysis_run_id: UUID
    answer: StructuredAnswer | None = None
    clarification: Clarification | None = None
    unsupported: Unsupported | None = None
    # The tool's result with display strings (chart spec, table, provenance, warnings).
    result: PresentedResult | None = None
    # The display table keeps at most TABLE_ROWS rows; this is its full row count.
    table_rows_total: int | None = None
    # Lists in result.data longer than TABLE_ROWS items keep their first TABLE_ROWS; these
    # are their names (sorted). The lists a chart is drawn from are never shortened.
    data_lists_truncated: list[str] = []
    explanation_source: ExplanationSource | None = None


class StageEvent(BaseModel):
    event: Literal["stage"] = "stage"
    stage: Stage


class ResultEvent(BaseModel):
    event: Literal["result"] = "result"
    data: QuestionResponse


class ErrorEvent(BaseModel):
    """The API's usual error shape (Build Guide Appendix C) as the stream's last event."""

    event: Literal["error"] = "error"
    error: ErrorDetail


StreamEvent = Annotated[StageEvent | ResultEvent | ErrorEvent, Field(discriminator="event")]


class StreamEventDoc(RootModel[StreamEvent]):
    """One Server-Sent Event of the stream route: its data line is this JSON (OpenAPI only)."""
