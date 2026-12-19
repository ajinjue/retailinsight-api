"""Control text grounding (TD-064): clarification and refusal text may only use numbers the
routing call was given (owner decisions 2026-12-19, docs/build-log.md)."""

from __future__ import annotations

import json
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from app.ai.grounding.control import (
    ControlFacts,
    check_clarification,
    check_control_text,
    refusal_problems,
)

REPLAY = Path(__file__).parent / "data" / "control_replay.json"


@cache
def replay() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(REPLAY.read_text(encoding="utf-8"))
    return data


def facts(
    question: str = "Show me sales",
    *,
    locale: str = "en-CA",
    dataset: str = "demo-en-CA",
    columns: list[str] | None = None,
    days: dict[str, str] | None = None,
) -> ControlFacts:
    """The demo dataset as the routing call saw it (coverage Jun 1, 2025 to Nov 30, 2026)."""
    data = replay()["datasets"][dataset]
    first, last = (date.fromisoformat(d) for d in data["coverage"])
    return ControlFacts(
        question=question,
        columns=columns if columns is not None else data["columns"],
        locale=locale,
        currency=data["currency"],
        anchor_date=last,
        coverage=(first, last),
        periods=data["periods"],
        days=days or {},
    )


def ok(text: str, f: ControlFacts | None = None, *, scales: bool = False) -> bool:
    return check_control_text([text], f or facts(), scales=scales).ok


def kinds(text: str, f: ControlFacts | None = None) -> set[str]:
    return {p.kind for p in check_control_text([text], f or facts()).problems}


# ----- every saved clarification and refusal, each answer once (owner-reviewed) -----


def _case_id(case: dict[str, Any]) -> str:
    return f"{case['id']}-{case['run']}"


@pytest.mark.parametrize("case", replay()["cases"], ids=_case_id)
def test_each_saved_control_text_keeps_its_reviewed_outcome(case: dict[str, Any]) -> None:
    f = facts(case["question"], dataset=case["dataset"])
    if case["kind"] == "clarification":
        checked = check_clarification(case["text"], case["options"], f)
        outcome = (
            "templated"
            if checked.templated
            else f"dropped {checked.dropped}"
            if checked.dropped
            else "unchanged"
        )
    else:
        problems = refusal_problems(case["reason"], case["missing_fields"], case["suggestion"], f)
        outcome = "templated" if problems else "unchanged"
    assert outcome == case["expected"]


def test_the_replay_changes_only_u05() -> None:
    changed = {(c["id"], c["expected"]) for c in replay()["cases"] if c["expected"] != "unchanged"}
    assert changed == {("U05", "dropped 1"), ("U05", "templated")}
    assert len(replay()["cases"]) >= 90


def test_u05_december_2026_is_caught_as_a_date_outside_the_data() -> None:
    f = facts("What were sales in December 2027?")
    assert kinds("December 2026 (data ends Nov 30, so only partial)", f) == {"date"}
    assert kinds("Did you mean December 2026 (which is not yet complete)?", f) == {"date"}
    assert ok("December 2025", f)


# ----- must pass -----

LIVE_OPTIONS = {
    "en-CA": [
        "Full dataset (Jun 2025 to Nov 2026)",
        "Last month (November 2026)",
        "This quarter so far (Oct 1 to Nov 30, 2026)",
        "Year to date (2026)",
    ],
    "fr-CA": [
        "Toutes les données (juin 2025 à nov. 2026)",
        "Le mois dernier (novembre 2026)",
        "Ce trimestre jusqu'ici (1er oct. au 30 nov. 2026)",
        "Depuis le début de l'année (2026)",
    ],
}


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA"])
def test_the_live_period_options_pass(locale: str) -> None:
    question = "Show me sales" if locale == "en-CA" else "Montre-moi les ventes"
    checked = check_clarification(
        "Which period?", LIVE_OPTIONS[locale], facts(question, locale=locale)
    )
    assert checked.problems == () and checked.kept == LIVE_OPTIONS[locale]


def test_a_refusal_naming_the_columns_passes() -> None:
    f = facts("What is our profit margin?")
    assert not refusal_problems(
        "Profit margin needs costs per sale; I can only total them.",
        [],
        "Compare sales_amount with cost_amount by month.",
        f,
    )


def test_the_day_of_week_refusal_passes() -> None:
    f = facts("Which day of the week sells best?")
    assert not refusal_problems(
        "There is no weekday column, so sales cannot be grouped by day of the week.",
        ["day of week"],
        "Add a weekday column in Prepare data, or look at sales by month.",
        f,
    )


def test_a_column_name_with_digits_is_a_name() -> None:
    f = facts("Sales by region?", columns=["region_2024", "sales_amount"])
    assert ok("Do you mean region_2024 or region 2024?", f)
    # another year glued to the same name is not a column: "2025" is checked as a number
    assert refusal_problems("No region_2025 column.", ["region_2025"], "", f) != ()


def test_the_questions_own_numbers_may_be_repeated() -> None:
    f = facts("Top 5 stores over $500 in Q3 2026?")
    assert ok("Top 5 stores over $500 in Q3 2026, by sales_amount or quantity?", f)
    assert kinds("Stores over 500%?", f) == {"number"}  # the same number as another kind


def test_the_buttons_dates_may_be_repeated() -> None:
    f = facts("Sales today?", days={"calendar.today": "2026-12-19"})
    assert ok("There is no data for Dec 19, 2026.", f)


@pytest.mark.parametrize(
    "text",
    [
        "Sales on Sep 14, 2025?",  # any day inside the data's coverage
        "Jul 1–Sep 30, 2026 or Apr 1–Jun 30, 2025?",
        "Q4 2025 or Q2 2026?",
        "October 2025?",
    ],
)
def test_any_period_inside_the_coverage_passes(text: str) -> None:
    assert ok(text)


@pytest.mark.parametrize(
    "text",
    [
        "Sales for the last 30 days?",
        "The past 12 months or the previous 8 weeks?",
        "Last thirty days?",
        "Last 30 or 90 days?",
        "Last 30 days vs the 30 days before",
        "The 3 months prior or the 2 weeks earlier?",
        "Top 50 products or bottom 10?",
        "Which two periods should I compare?",
        "Les 30 derniers jours?",
        "Les 30 ou 90 derniers jours?",
        "Les 30 jours précédents?",
        "Les 12 derniers mois?",
        "Quelles deux périodes, ou deux colonnes?",
    ],
)
def test_the_approved_wordings_pass(text: str) -> None:
    assert ok(text)


@pytest.mark.parametrize(
    "field",
    [
        "Customer satisfaction rating (e.g. 1-5 stars, CSAT, NPS)",
        "Customer satisfaction rating (for example a 1-5 score)",
        "Score from 1 to 10",
        "Note de 1 à 5",
        "Satisfaction sur une échelle de 1 à 10",
        "1-5 étoiles",
    ],
)
def test_a_rating_scale_passes_in_missing_fields_only(field: str) -> None:
    assert ok(field, scales=True)
    assert not ok(field)


# ----- must fail -----

INVENTED = {
    "en-CA": {
        "amount": ("Sales were $12,345.67 last month.", "number"),
        "percentage": ("Revenue fell 40% last month.", "number"),
        "count": ("You have 17 stores.", "number"),
        "date": ("Sales stopped on Dec 15, 2026.", "date"),
        "month": ("May 2025 was quiet.", "date"),
        "number_word": ("You have seventeen stores.", "number_word"),
        "quantity_word": ("Sales doubled last month.", "quantity_word"),
    },
    "fr-CA": {
        "amount": ("Les ventes étaient de 12 345,67 $.", "number"),
        "percentage": ("Les ventes ont baissé de 40 %.", "number"),
        "count": ("Vous avez 17 magasins.", "number"),
        "date": ("Les ventes ont cessé le 15 déc. 2026.", "date"),
        "month": ("Mai 2025 était calme.", "date"),
        "number_word": ("Vous avez quinze magasins.", "number_word"),
        "quantity_word": ("Les ventes ont doublé, deux fois plus.", "quantity_word"),
    },
}
CASES = [(loc, name) for loc, texts in INVENTED.items() for name in texts]


@pytest.mark.parametrize(("locale", "name"), CASES)
def test_an_invented_number_in_the_question_templates_the_clarification(
    locale: str, name: str
) -> None:
    text, kind = INVENTED[locale][name]
    checked = check_clarification(text, ["Yes", "No"], facts(locale=locale))
    assert checked.templated and kind in {p.kind for p in checked.problems}


@pytest.mark.parametrize(("locale", "name"), CASES)
def test_an_invented_number_in_an_option_drops_that_option(locale: str, name: str) -> None:
    text, kind = INVENTED[locale][name]
    options = [*LIVE_OPTIONS[locale][:2], text]
    checked = check_clarification("Which period?", options, facts(locale=locale))
    assert not checked.templated and checked.dropped == 1
    assert checked.kept == LIVE_OPTIONS[locale][:2]
    assert kind in {p.kind for p in checked.problems}


@pytest.mark.parametrize(("locale", "name"), CASES)
@pytest.mark.parametrize("where", ["reason", "suggestion", "missing"])
def test_an_invented_number_anywhere_in_a_refusal_fails_it(
    locale: str, name: str, where: str
) -> None:
    text, kind = INVENTED[locale][name]
    parts = {"reason": "No such data.", "suggestion": "", "missing": "stock"}
    parts[where] = text
    problems = refusal_problems(
        parts["reason"], [parts["missing"]], parts["suggestion"], facts(locale=locale)
    )
    assert kind in {p.kind for p in problems}


def test_too_few_options_left_templates_the_clarification() -> None:
    checked = check_clarification(
        "Which period?", ["Last month (November 2026)", "Sales of $9,999"], facts()
    )
    assert checked.templated and checked.dropped == 1


@pytest.mark.parametrize(
    "text",
    [
        "Sales for the last 3661 days?",  # over the last_n_days limit
        "The last 523 weeks?",
        "Top 51 products?",  # over the top_bottom_n limit
        "Top 10% of products?",  # an amount, not a count
        "Top 10 $ products?",
        "Last 30 or 9999 days?",  # each N of a list is checked
        "30 days of data?",  # no recent-period wording
        "The 30 days of data?",
        "50 stores?",  # a bare limit gets nothing
        "3,660 rows?",
        "4 options?",
        "Two stores?",  # "two" only before periods, columns, measures or values
        "2 products?",
        "Deux magasins?",
        "$2 values?",
        "December 2026 so far?",  # partly or wholly outside the data
        "Q4 2026?",  # 2 of its 3 months in the data (each period checked alone)
        "Q2 2025?",  # 1 of 3
        "Q1 2027?",  # none
        "Full year 2025?",  # 7 of 12 months
        "Sales in 2025 or 2027?",
        "Les 30 derniers dollars?",
    ],
)
def test_near_misses_of_the_approved_wordings_fail(text: str) -> None:
    assert not ok(text)


@pytest.mark.parametrize(
    "field",
    [
        "Satisfaction 1-50 score",  # beyond 10
        "Rating 5-1",  # not increasing
        "Rating 0-5",  # starts at 0
        "1-5 stores",  # not a scale word
        "1-5% score",
        "Score of 1.5 to 5",
    ],
)
def test_near_miss_scales_fail_even_in_missing_fields(field: str) -> None:
    assert not ok(field, scales=True)


# ----- review findings (code review and security review, 2026-12-19) -----


def mid_month_facts(question: str = "Show me sales") -> ControlFacts:
    """Data from Jun 15, 2025 to Nov 10, 2026, with no named periods."""
    return ControlFacts(
        question, ["sales_amount"], "en-CA", "CAD", None, (date(2025, 6, 15), date(2026, 11, 10))
    )


@pytest.mark.parametrize(
    ("text", "passes"),
    [
        ("June 2025?", False),  # the data starts on the 15th
        ("November 2026?", False),  # it ends on the 10th
        ("July 2025?", True),
        ("Jun 15, 2025 to Nov 10, 2026", True),
        ("Q3 2025?", True),
        ("Q2 2025?", False),
        ("2026?", False),
        ("Sep 1, 2025?", True),
    ],
)
def test_only_whole_months_quarters_and_years_inside_the_coverage_pass(
    text: str, passes: bool
) -> None:
    assert ok(text, mid_month_facts()) is passes


def test_the_year_of_the_anchor_is_named_so_year_to_date_passes() -> None:
    assert ok("Year to date (2026)")  # the demo anchor is Nov 30, 2026
    assert not ok("Year to date (2025)")  # 2025 is only partly in the data


@pytest.mark.parametrize(
    ("question", "text"),
    [
        ("Produits au-dessus de 500 $ ?", "Le top 10\u202f500 produits?"),
        ("Produits au-dessus de 500 $ ?", "Le top 10\u00a0500 produits?"),
        ("Ventes de 12 et 500 ?", "Les 12\u202f500 derniers jours?"),
        ("Over 500?", "Top 1,500 stores?"),
    ],
)
def test_n_that_is_a_digit_group_of_a_longer_number_is_never_masked(
    question: str, text: str
) -> None:
    locale = "fr-CA" if "Produits" in question or "Ventes" in question else "en-CA"
    assert not ok(text, facts(question, locale=locale))


@pytest.mark.parametrize(
    ("text", "locale"),
    [
        ("Top 10 M$ in sales?", "en-CA"),
        ("Top 10k sales?", "en-CA"),
        ("Top 10 k$ of sales?", "en-CA"),
        ("Le top 10 M$ de ventes?", "fr-CA"),
        ("Le top 10 Md$ de ventes?", "fr-CA"),
    ],
)
def test_a_magnitude_after_top_n_keeps_n_checked(text: str, locale: str) -> None:
    assert not ok(text, facts(locale=locale))


@pytest.mark.parametrize("field", ["Rating 1-5 $", "Rating 1-5 k", "Score 1 to 5 M$", "1-5% stars"])
def test_a_scale_followed_by_an_amount_mark_fails(field: str) -> None:
    assert not ok(field, scales=True)


def test_an_empty_question_keeps_the_options_that_pass() -> None:
    checked = check_clarification("", ["Last month (November 2026)", "Sales of $9,999"], facts())
    assert checked.kept == ["Last month (November 2026)"]
    assert checked.templated  # fewer than 2 options left
    checked = check_clarification("", ["Revenue", "Units"], facts())
    assert checked.problems == () and checked.kept == ["Revenue", "Units"]
