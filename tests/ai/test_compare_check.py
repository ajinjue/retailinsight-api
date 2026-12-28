"""The comparison check (owner decision 2026-12-28): the current amount first, then the
change, and never a direction word or a verb of being right before a signed number."""

from __future__ import annotations

from functools import cache

import pytest

from app.ai.compare_check import headline_problems
from app.ai.grounding import check_grounding
from app.presentation.answer import StructuredAnswer
from app.presentation.format import present
from app.presentation.templates import templated_answer
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, from_csv
from tests.analytics.test_ratio import PCT, _ctx

CSV = (
    "order_date,store,sales_amount\n"
    "2026-10-05,North,100\n2026-10-06,South,50\n2026-10-07,East,0\n"
    "2026-11-05,North,80\n2026-11-06,South,0\n2026-11-07,East,30\n"
)
NOV = {"start": "2026-11-01", "end": "2026-11-30"}
OCT = {"start": "2026-10-01", "end": "2026-10-31"}
SALES = {"column": "sales_amount", "agg": "sum"}


@cache
def sales(locale: str = "en-CA", dimension: str | None = None) -> PresentedResult:
    extra = {"dimension": dimension} if dimension else {}
    result = call(
        "compare_periods", from_csv(CSV), metric=SALES, period_a=NOV, period_b=OCT, **extra
    )
    return present(result, locale, "CAD")


@cache
def margin(locale: str = "en-CA") -> PresentedResult:
    result = call(
        "compare_periods", _ctx(), metric=PCT, period_a=NOV, period_b=OCT, dimension="category"
    )  # type: ignore[arg-type]
    return present(result, locale, "CAD")


def problems(headline: str, result: PresentedResult, details: list[str] | None = None) -> list[str]:
    answer = StructuredAnswer(
        headline=headline,
        details=details or ["Based on the data."],
        caveats=[],
        explanation_source="ai",
    )
    return [p.text for p in headline_problems(answer, result)]


@pytest.mark.parametrize(
    ("headline", "locale"),
    [
        (
            "Sales were $110.00 in November 2026, a change of -$40.00 (-26.7%) from October 2026.",
            "en-CA",
        ),
        (
            "Les ventes ont atteint 110,00 $ en novembre 2026, soit une variation de "
            "-40,00 $ (-26,7 %).",
            "fr-CA",
        ),
        ("Sales were $110.00 in November 2026.", "en-CA"),  # no change named: nothing to order
    ],
)
def test_the_current_amount_first_passes(headline: str, locale: str) -> None:
    assert problems(headline, sales(locale)) == []


@pytest.mark.parametrize(
    "headline",
    [
        "Sales in November 2026 were -$40.00 (-26.7%) compared with October 2026.",  # the live case
        "Sales were down -$40.00 to $110.00.",  # a double negative
        "Sales changed by -$40.00 (-26.7%) to $110.00.",  # the change first
        "Sales rose +$30.00 to $110.00 in East.",
        "Overall, the change was -$40.00: sales were $110.00 against $150.00.",
    ],
)
def test_the_change_first_or_signed_twice_fails(headline: str) -> None:
    assert problems(headline, sales("en-CA", "store")) != []


def test_french_double_signs_fail() -> None:
    assert (
        problems("Une baisse de -40,00 $ : les ventes ont atteint 110,00 $.", sales("fr-CA")) != []
    )
    assert problems("Les ventes étaient -40,00 $ en baisse.", sales("fr-CA")) != []


def test_a_grouped_headline_about_one_group_needs_no_total() -> None:
    grouped = sales("en-CA", "store")
    assert problems("North sales were $80.00, a change of -$20.00 (-20.0%).", grouped) == []
    # Another group's value before this group's change is not its own value.
    assert problems("North had $80.00 while South changed by -$50.00 (-100.0%).", grouped) != []


def test_a_zero_base_has_no_percentage_to_require() -> None:
    grouped = sales("en-CA", "store")
    assert problems("East sales were $30.00, a change of +$30.00 from $0.00.", grouped) == []


def test_a_gross_margin_changes_in_points() -> None:
    result = margin()
    first = result.display.table.rows[0]  # type: ignore[union-attr]
    value, points = first[1], first[3]
    ok = f"{first[0]} had a gross margin of {value}, a change of {points}."
    assert problems(ok, result) == []
    short = points.split(" ")[0]  # "+2.5" written with "points" only
    assert problems(f"{first[0]} changed by {short} points to {value}.", result) != []
    assert problems(f"The gross margin rose {short} points.", result) != []


def test_other_tools_are_not_checked() -> None:
    result = present(call("aggregate_metric", from_csv(CSV), metric=SALES), "en-CA", "CAD")
    assert problems("Sales were down -$40.00.", result) == []


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA", "en-US", "en-GB"])
@pytest.mark.parametrize("dimension", [None, "store"])
def test_the_templated_answer_passes_its_own_check_and_grounding(
    locale: str, dimension: str | None
) -> None:
    result = sales(locale, dimension)
    answer = templated_answer(result)
    assert [p.text for p in headline_problems(answer, result)] == []
    assert check_grounding(answer.texts(), result).ok
    value_a = result.display.values["period_a.value"]
    assert answer.headline.index(value_a) < answer.headline.index(result.display.values["change"])


def test_the_templated_answer_drops_a_missing_percentage() -> None:
    csv = "order_date,sales_amount\n2026-10-05,0\n2026-11-05,30\n"
    result = present(
        call("compare_periods", from_csv(csv), metric=SALES, period_a=NOV, period_b=OCT),
        "en-CA",
        "CAD",
    )
    headline = templated_answer(result).headline
    assert "(—)" not in headline and "+$30.00 from" in headline
