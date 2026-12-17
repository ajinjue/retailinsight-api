"""A lower limit below zero is not mentioned when no checked value is negative (owner,
2026-12-16): no sale can fall below it. It stays in the result's data and display, for "How
this was calculated", but the explanation call never sees it, grounding refuses it in an
answer and the templated answer gives the upper limit only."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd
import pytest

from app.ai.context import explanation_payload
from app.ai.grounding import check_grounding
from app.presentation.format import present
from app.presentation.templates import templated_answer
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo, manual

SALES = {"column": "sales_amount", "agg": "sum"}


def by_product(locale: str = "en-CA") -> PresentedResult:
    # S27: the demo's products; Q1 - 1.5 x IQR is -31,564.67 and no product sold below zero.
    result = call("outlier_check", demo(), metric=SALES, dimension="product_name")
    return present(result, locale, "CAD")  # type: ignore[arg-type]


def test_a_negative_lower_limit_is_kept_in_the_result_but_not_shown_to_the_model() -> None:
    presented = by_product()
    assert presented.data["bounds"]["lower"] < 0
    assert presented.display.values["bounds.lower"] == "-$31,564.67"
    values = explanation_payload(presented)["values"]
    assert (
        "bounds.lower" not in values
        and values["bounds.upper"] == presented.display.values["bounds.upper"]
    )


@pytest.mark.parametrize(
    ("locale", "detail"),
    [
        ("en-CA", "Usual range: up to $66,021.27."),
        ("fr-CA", "Plage habituelle : jusqu'à 66\u00a0021,27\u00a0$."),
    ],
)
def test_the_template_gives_the_upper_limit_only(locale: str, detail: str) -> None:
    presented = by_product(locale)
    answer = templated_answer(presented)
    assert detail in answer.details
    assert check_grounding(answer.texts(), presented).ok


def test_grounding_refuses_the_hidden_lower_limit_in_an_answer() -> None:
    presented = by_product()
    report = check_grounding(["Usual range: -$31,564.67 to $66,021.27."], presented)
    assert [p.text for p in report.problems] == ["-$31,564.67"]
    assert check_grounding(["Usual range: up to $66,021.27."], presented).ok


def test_the_focus_answer_hides_it_too() -> None:
    result = call(
        "outlier_check",
        demo(),
        metric=SALES,
        grain="day",
        date_range={"start": "2026-11-30", "end": "2026-11-30"},
    )
    presented = present(result, "en-CA", "CAD")
    assert round(presented.data["bounds"]["lower"], 2) == -945.67
    assert "bounds.lower" not in explanation_payload(presented)["values"]


def frame_result(values: list[int]) -> PresentedResult:
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(len(values))]
    frame = pd.DataFrame({"day": days, "units": values})
    ctx = manual(frame, {"day": "date", "units": "integer"})
    result = call("outlier_check", ctx, metric={"column": "units", "agg": "sum"}, grain="day")
    return present(result, "en-CA", "CAD", {"day": "date"})


@pytest.mark.parametrize(
    ("values", "shown"),
    [
        ([-40, 10, 12, 11, 13, 12, 10, 300], True),  # a negative value (a refund day): kept
        ([100, 101, 102, 103, 104, 105, 400], True),  # a lower limit above zero: kept
        ([0, 0, 0, 100, 100, 100, 100, 100], False),  # zero is not negative
    ],
)
def test_the_limit_is_shown_when_a_value_is_negative_or_it_is_not_below_zero(
    values: list[int], shown: bool
) -> None:
    presented = frame_result(values)
    lower: Any = presented.data["bounds"]["lower"]
    assert (lower >= 0 or min(values) < 0) is shown
    assert ("bounds.lower" in explanation_payload(presented)["values"]) is shown
    detail = templated_answer(presented).details[0]
    assert detail.startswith("Usual range: up to") is not shown
