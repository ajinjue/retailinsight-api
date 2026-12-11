"""The structured answer (FR-38): headline, details and caveats, with their limits.

ExplanationDraft is what the explanation call returns (structured outputs): its JSON schema has
types and required fields only, since the API's grammar does not take length limits.
StructuredAnswer is what users get: the limits below are checked here, after the draft has
been sanitised, so a draft over a limit fails validation and is regenerated once, then
replaced by the templated answer (app/presentation/templates.py).

Words are separated by ordinary whitespace only: a number that format.py writes with no-break
spaces ("1 234,50 $" in fr-CA) is one word, as it reads.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

HEADLINE_WORDS = 25
DETAIL_WORDS = 40
CAVEAT_WORDS = 25
MAX_DETAILS = 3
MAX_CAVEATS = 3
# Character caps for sanitising (well above the word limits; they bound pathological input).
HEADLINE_CHARS = 300
ITEM_CHARS = 400

_WORD_BREAK = re.compile(r"[^\S\u00a0\u202f]+")

ExplanationSource = Literal["ai", "template"]


def count_words(text: str) -> int:
    return len([part for part in _WORD_BREAK.split(text.strip()) if part])


def _limit(words: int) -> Any:
    def check(text: str) -> str:
        if not text.strip():
            raise ValueError("must not be empty")
        if count_words(text) > words:
            raise ValueError(f"must have at most {words} words")
        return text

    return AfterValidator(check)


Headline = Annotated[str, _limit(HEADLINE_WORDS)]
Detail = Annotated[str, _limit(DETAIL_WORDS)]
Caveat = Annotated[str, _limit(CAVEAT_WORDS)]


class ExplanationDraft(BaseModel):
    """The explanation call's output (its schema is sent as output_config.format)."""

    model_config = ConfigDict(extra="forbid")

    headline: str
    details: list[str]
    caveats: list[str]


class StructuredAnswer(BaseModel):
    """A checked answer: sanitised, within the limits and (for "ai") grounded."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    headline: Headline
    details: Annotated[list[Detail], Field(min_length=1, max_length=MAX_DETAILS)]
    caveats: Annotated[list[Caveat], Field(max_length=MAX_CAVEATS)] = []
    explanation_source: ExplanationSource

    def texts(self) -> list[str]:
        """Every text field, in reading order (grounding checks each)."""
        return [self.headline, *self.details, *self.caveats]

    def plain_text(self) -> str:
        """The plain-text copy saved with the assistant message."""
        return "\n".join(self.texts())


def draft_schema() -> dict[str, Any]:
    """The JSON schema of ExplanationDraft for output_config.format (strict-compatible)."""
    properties = {
        "headline": {"type": "string", "description": f"At most {HEADLINE_WORDS} words."},
        "details": {
            "type": "array",
            "items": {"type": "string"},
            "description": f"1 to {MAX_DETAILS} items, each at most {DETAIL_WORDS} words.",
        },
        "caveats": {
            "type": "array",
            "items": {"type": "string"},
            "description": f"0 to {MAX_CAVEATS} items, each at most {CAVEAT_WORDS} words.",
        },
    }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }
