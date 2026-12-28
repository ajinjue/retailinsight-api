"""TD-103: a per-day answer must not name the overall day count as each group's divisor.

The live answer (owner's TD-077 test, 2026-12-28) said "with each day's total divided by its
548 calendar days with sales": 548 is every weekday's days together (calendar_days.with_sales),
while each weekday is divided by its own days. The calendar check refuses that number in a
sentence about dividing; the same number elsewhere ("across 548 days", true) still passes, so
earlier correct answers keep their verdicts (the grounding corpus is unchanged)."""

from __future__ import annotations

import json

import pytest

from app.ai.calendar_check import CALENDAR, calendar_problems
from app.ai.explain import check_draft
from app.presentation.answer import StructuredAnswer
from app.presentation.templates import app_details
from tests.ai.test_calendar_check import presented


def answer(*details: str) -> StructuredAnswer:
    return StructuredAnswer(
        headline="Saturday has the highest sales per day.",
        details=list(details),
        caveats=[],
        explanation_source="ai",
    )


def test_the_live_sentence_is_refused_and_regenerated() -> None:
    result = presented("day_of_week", "en-CA")
    assert result.display.values["calendar_days.with_sales"] == "548"
    live = json.dumps(
        {
            "headline": "Saturday has the highest sales per day.",
            "details": [
                "Each weekday's sales per day: each day's total divided by its 548 calendar "
                "days with sales."
            ],
            "caveats": [],
        }
    )
    checked, reason = check_draft(live, result)
    assert checked is None and reason == CALENDAR


@pytest.mark.parametrize(
    "detail",
    [
        "Sales per day are averaged across 548 days with sales, using 19,883 rows.",
        "Monday's total is divided by its 79 days with sales, per day.",
        "Each group's total is divided by its own days with sales, per day.",
    ],
)
def test_true_sentences_pass(detail: str) -> None:
    result = presented("day_of_week", "en-CA")
    assert calendar_problems(answer(detail), result) == ()


@pytest.mark.parametrize(
    "detail",
    [
        "Each weekday is divided by 548 days, per day.",
        "Les ventes par jour : chaque total est divisé par 548 jours avec ventes.",
    ],
)
def test_near_misses_fail(detail: str) -> None:
    result = presented("day_of_week", "en-CA")
    assert [p.text for p in calendar_problems(answer(detail), result)] == ["548"]


def test_the_app_still_writes_its_own_day_sentence() -> None:
    result = presented("day_of_week", "en-CA")
    [detail] = app_details(result)
    assert "divided by its days with sales" in detail
