"""The structured answer: word counting and the FR-38 limits."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.presentation.answer import StructuredAnswer, count_words, draft_schema


def test_a_french_number_with_no_break_spaces_is_one_word() -> None:
    assert count_words("Ventes de 1\u00a0234,50\u00a0$ en octobre") == 5
    assert count_words("Ventes de 1\u202f234 articles") == 4
    assert count_words("  a\tb\nc  ") == 3


def answer(**overrides: Any) -> StructuredAnswer:
    values: dict[str, Any] = {
        "headline": "Sales rose.",
        "details": ["One detail."],
        "caveats": [],
        "explanation_source": "ai",
    }
    values.update(overrides)
    return StructuredAnswer(**values)


@pytest.mark.parametrize(
    "overrides",
    [
        {"headline": "w " * 26},
        {"headline": " "},
        {"details": []},
        {"details": ["d"] * 4},
        {"details": ["w " * 41]},
        {"caveats": ["c"] * 4},
        {"caveats": ["w " * 26]},
        {"explanation_source": "model"},
    ],
)
def test_limits_are_checked_after_parsing(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        answer(**overrides)


def test_answers_at_the_limits_are_accepted() -> None:
    full = answer(headline="w " * 25, details=["w " * 40] * 3, caveats=["w " * 25] * 3)
    assert len(full.texts()) == 7
    assert full.plain_text().count("\n") == 6


def test_the_output_schema_has_types_and_required_fields_only() -> None:
    schema = draft_schema()
    assert schema["required"] == ["headline", "details", "caveats"]
    assert schema["additionalProperties"] is False
    text = str(schema)
    assert "maxItems" not in text and "maxLength" not in text and "minItems" not in text
