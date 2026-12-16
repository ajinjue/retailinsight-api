"""The two control tools (PRD 10.2): ask one focused question, or decline honestly.

They compute nothing. Their text is AI-written, so it is sanitised before anyone sees it
(app/presentation/sanitize.py); the limits here bound what is accepted at all.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

ASK_CLARIFICATION = "ask_clarification"
REPORT_UNSUPPORTED = "report_unsupported"
MAX_OPTIONS = 4
MAX_MISSING_FIELDS = 5

ASK_DESCRIPTION = (
    "Ask one focused question about the single most important unclear choice (for example "
    "which column means sales, or which period); never two questions in one. Nothing is "
    "computed. Up to 4 short options the user can pick, or an empty list."
)
UNSUPPORTED_DESCRIPTION = (
    "Decline a request no analytical tool can answer with this dataset (missing columns, a "
    "derived measure such as margin that no column holds, forecasts, external data, "
    "recommendations without a defined method). Name what is missing and suggest a supported "
    "analysis or the data-preparation step that adds it. Nothing is computed."
)

_Short = Annotated[str, Field(min_length=1, max_length=300)]
_Label = Annotated[str, Field(min_length=1, max_length=120)]


class AskClarificationParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question: _Short
    # Optional (step 5.1b): a clarification without options is still a valid question.
    options: Annotated[list[_Label], Field(max_length=MAX_OPTIONS)] = []


class ReportUnsupportedParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: _Short
    # Optional (step 5.1b): a decline may name no missing field and suggest nothing.
    missing_fields: Annotated[list[_Label], Field(max_length=MAX_MISSING_FIELDS)] = []
    suggested_alternative: Annotated[str, Field(max_length=300)] = ""
