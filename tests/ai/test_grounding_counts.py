"""Grounding: the three structural counts allowed in their own wording (fix/explanation-retry).

The real demo result for "Top 5 categories by sales" (top_bottom_n, n=5, category, sum of
sales_amount): 5 rows shown of 8 groups, period Jun 1, 2025 to Nov 30, 2026 (18 whole
months). So "the remaining three" (8 - 5), "the next N" for N up to 4, "the other four"
(5 - 1) and "18 months" pass; everything else is checked as before, except two mismatches
that fail for top_bottom_n: "N months" with another N, and "the next N" beyond 4.
"""

from __future__ import annotations

import time
from functools import cache

import pytest

from app.ai.grounding import Problem, check_grounding, loggable_words
from app.presentation.format import present
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo, from_csv

SALES = {"column": "sales_amount", "agg": "sum"}


@cache
def top5(locale: str = "en-CA") -> PresentedResult:
    result = call("top_bottom_n", demo(), metric=SALES, dimension="category", n=5)
    return present(result, locale, "CAD")  # type: ignore[arg-type]


def passes(text: str, result: PresentedResult) -> bool:
    return check_grounding([text], result).ok


def test_the_demo_result_is_the_one_from_the_log() -> None:
    result = top5()
    assert result.display.table is not None and len(result.display.table.rows) == 5
    assert result.display.values["groups"] == "8"
    assert result.date_range is not None
    assert (
        result.date_range.period_start.isoformat(),
        result.date_range.period_end.isoformat(),
    ) == (
        "2025-06-01",
        "2026-11-30",
    )


# ----- the three counts pass in their own wording -----


@pytest.mark.parametrize(
    "text",
    [
        # a. the groups not shown (8 - 5 = 3)
        "The remaining three categories add less.",
        "The remaining 3 categories add less.",
        "The other three categories are not shown.",
        "The other 3 categories are not shown.",
        # b. the rows after the first (5 - 1 = 4; "the next" may be fewer)
        "The next four categories follow.",
        "The next 4 categories follow.",
        "The other four categories trail far behind.",
        "The other 4 categories trail far behind.",
        "The next three categories are Home & Kitchen, Toys & Games and Sports & Outdoors.",
        "The next 3 categories are Home & Kitchen, Toys & Games and Sports & Outdoors.",
        "The next two categories are close.",
        # c. the calendar months of a whole-month period (18)
        "This covers eighteen months.",
        "This covers 18 months.",
        # passes today (a rank cell is 3) and still passes
        "The other 3 categories",
    ],
)
def test_the_three_counts_pass_in_english(text: str) -> None:
    assert check_grounding([text], top5()).problems == ()


@pytest.mark.parametrize(
    "text",
    [
        "Les trois catégories restantes pèsent moins.",
        "Les 3 catégories restantes pèsent moins.",
        "Les trois autres catégories ne sont pas affichées.",
        "Les 3 autres catégories ne sont pas affichées.",
        "Les quatre suivantes sont loin derrière.",
        "Les 4 catégories suivantes sont loin derrière.",
        "Les trois suivantes sont Maison et cuisine, Jouets et jeux, Sports et plein air.",
        "Les quatre autres catégories suivent.",
        "Les 4 autres catégories suivent.",
        "La période couvre dix-huit mois.",
        "La période couvre 18 mois.",
    ],
)
def test_the_three_counts_pass_in_french(text: str) -> None:
    assert check_grounding([text], top5("fr-CA")).problems == ()


def test_two_months_compared_passes_for_compare_periods() -> None:
    result = call(
        "compare_periods",
        demo(),
        metric=SALES,
        period_a={"preset": "last_month"},
        period_b={"start": "2025-10-01", "end": "2025-10-31"},
    )
    assert passes("The two months compared differ.", present(result, "en-CA", "CAD"))
    assert passes("Les deux mois comparés diffèrent.", present(result, "fr-CA", "CAD"))


def test_months_of_a_partial_period_use_the_existing_checks() -> None:
    """18 monthly rows, the first month partial: "18 months" is the row count (as before)."""
    result = call(
        "time_series_summary",
        demo(),
        metric=SALES,
        grain="month",
        date_range={"start": "2025-06-15", "end": "2026-11-30"},
    )
    shown = present(result, "en-CA", "CAD")
    assert shown.display.table is not None and len(shown.display.table.rows) == 18
    assert passes("Sales over 18 months.", shown)
    assert passes("Les ventes sur 18 mois.", present(result, "fr-CA", "CAD"))
    assert not passes("Sales over 17 months.", shown)


# ----- still strict -----


@pytest.mark.parametrize(
    "text",
    [
        "Three of the stores grew.",
        "The top twelve stores lead.",
        "The next six categories follow.",
        "The next five categories follow.",  # only 4 follow the first
        "The next 5 categories follow.",
        "Sales rose forty percent.",
        "Electronics sold four times as much.",
        "Electronics passed four million.",
        "Electronics sold twice as much.",
        "Electronics passed half a million.",
        "This covers seventeen months.",
        "This covers 17 months.",
        "This covers 8 months.",  # 8 is the number of groups, not of months
        "This covers eight months.",
        "Electronics took $870,018.77.",  # a changed amount
        "Electronics took $870,019.",
        # never an amount, even in the counts' own wording
        "The next four percent of sales.",
        "The remaining three million.",
        "The remaining 3% of sales.",
        "Over 10-18 months.",
        "Over 1,018 months.",
        "The remaining 3 CAD.",
        "The next -3 categories.",
        "The next 3.5 categories.",
    ],
)
def test_strict_cases_still_fail_in_english(text: str) -> None:
    assert not passes(text, top5()), text


@pytest.mark.parametrize(
    "text",
    [
        "Trois des magasins ont progressé.",
        "Les douze premiers magasins.",
        "Les six suivantes.",
        "Les cinq suivantes.",
        "Les 5 suivantes.",
        "Les ventes ont augmenté de quarante pour cent.",
        "Électronique a vendu quatre fois plus.",
        "Électronique dépasse quatre millions.",
        "Électronique a doublé.",
        "La période couvre dix-sept mois.",
        "La période couvre 8 mois.",
        "La période couvre huit mois.",
        "Les trois millions restants.",
        "Les 3 % restants.",
        "Les quatre pour cent suivants.",
    ],
)
def test_strict_cases_still_fail_in_french(text: str) -> None:
    assert not passes(text, top5("fr-CA")), text


def test_the_wrong_months_count_fails_even_when_the_number_is_structural() -> None:
    found = [
        (p.kind, p.text) for p in check_grounding(["8 months", "eight months"], top5()).problems
    ]
    assert found == [("number", "8"), ("number_word", "eight")]


def test_the_exemptions_are_only_for_top_bottom_n() -> None:
    stores = present(
        call("group_by_dimension", demo(), metric=SALES, dimension="store_location"), "en-CA", "CAD"
    )
    assert not passes("The remaining three stores.", stores)
    assert not passes("The next three stores.", stores)
    assert passes("This covers 18 months.", stores)  # the months count applies to any tool


# ----- logging -----


def test_only_words_from_the_fixed_lists_are_loggable() -> None:
    problems = [
        Problem("number_word", "Three"),
        Problem("number_word", "dix-sept"),
        Problem("quantity_word", "deux fois"),
        Problem("number_word", "Three"),  # once only
        Problem("number", "8"),  # a number: never logged
        Problem("glued", "Cable2m"),
        Problem("number_word", "Secret Brand"),  # not from the lists
        Problem("date", "October 2019"),
    ]
    assert loggable_words(problems) == ["three", "dix-sept", "deux fois"]
    assert len(loggable_words([Problem("number_word", w) for w in _MANY])) == 5


_MANY = ["two", "three", "four", "five", "six", "seven", "eight"]


# ----- security review: the exemptions never cover an amount, ratio, unit or time span -----


@pytest.mark.parametrize(
    "text",
    [
        "The remaining 3k units.",
        "The other 4M in sales.",
        "The next 4x growth.",
        "The next 2K.",
        "The remaining three-quarters of sales.",
        "The other four-fifths of revenue.",
        "The next two thirds of sales.",
        "The remaining three-fold rise.",
        "The remaining three bps.",
        "The remaining three basis points.",
        "The next three years look strong.",
        "The next four quarters look strong.",
        "The remaining three grand.",
        "The next three bucks.",
        "The other four tenths of sales.",
        "The next three 004 units.",
    ],
)
def test_the_exemptions_never_cover_amounts_ratios_units_or_time_spans(text: str) -> None:
    assert not passes(text, top5()), text


@pytest.mark.parametrize(
    "text",
    [
        "Les trois quarts restants.",
        "Les quatre cinquièmes suivants.",
        "Les quatre autres milliers.",
        "Les quatre semaines suivantes.",
        "Les trois années restantes.",
        "Les quatre autres M$.",
    ],
)
def test_the_exemptions_never_cover_amounts_or_time_spans_in_french(text: str) -> None:
    assert not passes(text, top5("fr-CA")), text


def test_the_grouping_dimension_names_what_is_counted() -> None:
    stores = present(
        call("top_bottom_n", demo(), metric=SALES, dimension="store_location", n=3), "en-CA", "CAD"
    )
    assert passes("The next two store locations follow.", stores)
    assert not passes("The next two weeks follow.", stores)


def test_counts_stay_fast_on_a_long_field() -> None:
    text = "the next 1 " * 40  # 440 characters: over the 400-character field cap
    started = time.perf_counter()
    check_grounding([text], top5())
    assert time.perf_counter() - started < 1.0


# ----- code review -----


def test_a_list_of_months_counts_months_not_the_period() -> None:
    names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug"]
    rows = "".join(f"2026-0{i + 1}-15,{name},{100 + i}\n" for i, name in enumerate(names))
    ctx = from_csv(
        "day,month,sales\n" + rows, roles={"sales": "revenue", "day": "date", "month": "category"}
    )
    result = call(
        "top_bottom_n", ctx, metric={"column": "sales", "agg": "sum"}, dimension="month", n=5
    )
    shown = present(result, "en-CA", "CAD")
    assert passes("The top 5 months by sales.", shown)  # n, as on main
    assert passes("The next 4 months follow.", shown)
    assert passes("The remaining three months are not shown.", shown)


def test_the_months_count_is_the_data_the_result_covers() -> None:
    """Asked for 2025-01-01..2026-12-31; the demo covers 2025-06-01..2026-11-30 (18 months)."""
    result = call(
        "top_bottom_n",
        demo(),
        metric=SALES,
        dimension="category",
        n=5,
        date_range={"start": "2025-01-01", "end": "2026-12-31"},
    )
    shown = present(result, "en-CA", "CAD")
    assert passes("This covers 18 months.", shown)
    assert not passes("This covers 24 months.", shown)


def test_quatre_vingts_is_one_number_as_written() -> None:
    found = check_grounding(["Les quatre-vingts catégories restantes."], top5("fr-CA")).problems
    assert [(p.kind, p.text) for p in found] == [("number_word", "quatre-vingts")]
    assert loggable_words(found) == ["quatre-vingts"]
