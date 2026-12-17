"""The answer to "was <period> unusual?" is about that period (outlier_check focus).

The templated answer gives the verdict for the asked period and names the history it was
compared with, in every locale, and passes grounding; an AI answer that names another day,
gives the wrong yes or no, or leaves out the history is rejected (app/ai/verdict.py).
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import pandas as pd
import pytest

from app.ai.explain import check_draft
from app.ai.grounding import check_grounding
from app.ai.verdict import verdict_problems
from app.presentation.answer import StructuredAnswer
from app.presentation.format import present
from app.presentation.templates import templated_answer
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo, from_csv, manual

SALES = {"column": "sales_amount", "agg": "sum"}
LOCALES = ("en-CA", "fr-CA", "en-US", "en-GB")


def demo_focus(start: str, end: str, locale: str = "en-CA") -> PresentedResult:
    ctx = demo()
    types = {c.column_name: c.inferred_type for c in ctx.data.columns}
    result = call(
        "outlier_check", ctx, metric=SALES, grain="day", date_range={"start": start, "end": end}
    )
    return present(result, locale, "CAD", types)  # type: ignore[arg-type]


def small_focus(values: dict[date, int], day: date, locale: str = "en-CA") -> PresentedResult:
    frame = pd.DataFrame({"day": list(values), "units": list(values.values())})
    ctx = manual(frame, {"day": "date", "units": "integer"})
    result = call(
        "outlier_check",
        ctx,
        metric={"column": "units", "agg": "sum"},
        grain="day",
        date_range={"start": day.isoformat(), "end": day.isoformat()},
    )
    return present(result, locale, "CAD", {"day": "date"})  # type: ignore[arg-type]


# ----- the templated answer -----


@pytest.mark.parametrize(
    ("locale", "headline", "details"),
    [
        (
            "en-CA",
            "No, Nov 30, 2026 was not unusual.",
            [
                "Nov 30, 2026: $4,110.06. Compared with Nov 2–29, 2026.",
                "Also unusual earlier: Nov 27, 2026.",
            ],
        ),
        (
            "fr-CA",
            "Non, rien d'inhabituel le 30 nov. 2026.",
            [
                "30 nov. 2026 : 4 110,06 $. Comparé à la période 2–29 nov. 2026.",
                "Aussi inhabituel auparavant : 27 nov. 2026.",
            ],
        ),
    ],
)
def test_nov_30_is_not_unusual_and_says_against_what(
    locale: str, headline: str, details: list[str]
) -> None:
    presented = demo_focus("2026-11-30", "2026-11-30", locale)
    answer = templated_answer(presented)
    assert answer.headline == headline
    assert answer.details[:2] == details


def test_nov_24_to_30_names_the_unusual_day() -> None:
    answer = templated_answer(demo_focus("2026-11-24", "2026-11-30"))
    assert (
        answer.headline == "Yes, in Nov 24–30, 2026, Nov 27, 2026 was unusually high: $13,431.17."
    )
    assert answer.details[0] == "Compared with Oct 27–Nov 23, 2026."
    french = templated_answer(demo_focus("2026-11-24", "2026-11-30", "fr-CA"))
    assert french.headline == (
        "Oui, pour la période 24–30 nov. 2026, les ventes du 27 nov. 2026 sont inhabituellement "
        "élevées : 13\u00a0431,17\u00a0$."
    )


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize(
    ("start", "end"),
    [("2026-11-30", "2026-11-30"), ("2026-11-24", "2026-11-30"), ("2026-11-27", "2026-11-27")],
)
def test_every_templated_focus_answer_passes_its_own_checks(
    locale: str, start: str, end: str
) -> None:
    presented = demo_focus(start, end, locale)
    answer = templated_answer(presented)
    assert check_grounding(answer.texts(), presented).ok
    assert verdict_problems(answer, presented) == ()


START = date(2026, 1, 1)


def test_no_rows_and_too_little_history_give_no_verdict() -> None:
    values = {START + timedelta(days=i): 50 + i % 3 for i in range(40) if i != 35}
    empty = small_focus(values, START + timedelta(days=35))
    # A count of units is not money: "data", not "sales".
    assert templated_answer(empty).headline == "No data was recorded for Feb 5, 2026."
    french = small_focus(values, START + timedelta(days=35), "fr-CA")
    assert templated_answer(french).headline == "Aucune donnée n'a été enregistrée le 5 févr. 2026."
    short = small_focus(
        {START + timedelta(days=i): 50 for i in range(10)}, START + timedelta(days=9)
    )
    assert templated_answer(short).headline == (
        "There is not enough earlier data to judge Jan 10, 2026: only 9 earlier days."
    )
    short_fr = small_focus(
        {START + timedelta(days=i): 50 for i in range(10)}, START + timedelta(days=9), "fr-CA"
    )
    assert templated_answer(short_fr).headline == (
        "Il n'y a pas assez de données antérieures pour juger le 10 janv. 2026 : seulement 9 "
        "jours antérieurs."
    )
    for presented in (empty, french, short, short_fr):
        answer = templated_answer(presented)
        assert check_grounding(answer.texts(), presented).ok
        assert verdict_problems(answer, presented) == ()


def test_some_asked_days_without_rows_are_named_in_the_details() -> None:
    values = {START + timedelta(days=i): 50 + i % 3 for i in range(40) if i not in (33, 34)}
    frame = pd.DataFrame({"day": list(values), "units": list(values.values())})
    result = call(
        "outlier_check",
        manual(frame, {"day": "date", "units": "integer"}),
        metric={"column": "units", "agg": "sum"},
        grain="day",
        date_range={"start": "2026-01-31", "end": "2026-02-06"},
    )
    presented = present(result, "en-CA", "CAD", {"day": "date"})
    assert "5 of 7 days had data." in templated_answer(presented).details  # units: not money


# ----- AI answers -----


def answer(headline: str, *details: str) -> StructuredAnswer:
    return StructuredAnswer(
        headline=headline,
        details=list(details) or ["Checked."],
        caveats=[],
        explanation_source="ai",
    )


NOV_30 = "Compared with Nov 2–29, 2026."


@pytest.mark.parametrize(
    ("headline", "details", "rejected"),
    [
        ("No, Nov 30, 2026 was not unusual.", [NOV_30], []),
        ("Nov 30, 2026 was within the usual range.", [NOV_30], []),
        ("Show me: Nov 30, 2026 had $4,110.06 in sales, a normal day.", [NOV_30], []),
        # The live bug: "Yes" about another day, the asked day only in the details.
        (
            "Yes, one unusual day: Nov 27, 2026 had high sales.",
            [NOV_30, "Nov 30, 2026 was not flagged."],
            ["Nov 30, 2026", "yes"],
        ),
        ("Yes, Nov 30, 2026 was unusual.", [NOV_30], ["yes"]),
        ("Nov 30, 2026 was unusually high.", [NOV_30], ["yes"]),
        ("No, Nov 30, 2026 was not unusual.", ["Nothing else stood out."], ["Nov 2–29, 2026"]),
        ("Oui, le 30 nov. 2026 est inhabituel.", [NOV_30], ["Nov 30, 2026", "yes"]),
    ],
)
def test_the_verdict_check(headline: str, details: list[str], rejected: list[str]) -> None:
    presented = demo_focus("2026-11-30", "2026-11-30")
    problems = verdict_problems(answer(headline, *details), presented)
    assert [p.text for p in problems] == rejected


def test_no_verdict_rejects_any_yes_or_no() -> None:
    values = {START + timedelta(days=i): 50 + i % 3 for i in range(40) if i != 35}
    presented = small_focus(values, START + timedelta(days=35))
    baseline = "Compared with Jan 8–Feb 4, 2026."
    assert (
        verdict_problems(answer("No sales were recorded for Feb 5, 2026.", baseline), presented)
        == ()
    )
    bad = verdict_problems(answer("No, Feb 5, 2026 was not unusual.", baseline), presented)
    assert [p.text for p in bad] == ["no"]
    bad = verdict_problems(answer("Nothing unusual on Feb 5, 2026.", baseline), presented)
    assert [p.text for p in bad] == ["no"]


def test_results_without_focus_are_not_checked() -> None:
    result = call(
        "outlier_check", demo(), metric=SALES, grain="day", date_range={"preset": "last_quarter"}
    )
    presented = present(result, "en-CA", "CAD")
    assert verdict_problems(answer("Yes, three unusual days."), presented) == ()


def test_a_failed_verdict_is_a_rejected_draft() -> None:
    presented = demo_focus("2026-11-30", "2026-11-30")
    draft = {"headline": "Yes, Nov 27, 2026 was unusual.", "details": [NOV_30], "caveats": []}
    assert check_draft(json.dumps(draft), presented) == (None, "verdict")
    good: dict[str, Any] = {**draft, "headline": "No, Nov 30, 2026 was not unusual."}
    accepted, reason = check_draft(json.dumps(good), presented)
    assert accepted is not None and reason == ""


@pytest.mark.parametrize(
    ("locale", "text", "ok"),
    [
        ("fr-CA", "Comparé à la période 2–29 nov. 2026.", True),
        ("fr-CA", "Comparé à la période 5–29 nov. 2026.", False),  # Nov 5 is not shown
        ("fr-CA", "Comparé à la période 2–28 nov. 2026.", False),
        ("en-GB", "Compared with 2\u2009–\u200929 Nov 2026.", True),
        ("en-GB", "Compared with 3 – 29 Nov 2026.", False),
    ],
)
def test_a_day_range_ending_on_a_shown_date_is_checked_as_a_whole(
    locale: str, text: str, ok: bool
) -> None:
    # Masking the shown "29 nov. 2026" alone used to leave the "2–" behind as a number.
    assert check_grounding([text], demo_focus("2026-11-30", "2026-11-30", locale)).ok is ok


@pytest.mark.parametrize(
    ("locale", "headline"),
    [
        ("en-CA", "No sales were recorded for Nov 15, 2026."),
        ("fr-CA", "Aucune vente n'a été enregistrée le 15 nov. 2026."),
    ],
)
def test_a_money_metric_says_sales(locale: str, headline: str) -> None:
    lines = ["day,sales_amount"]
    day = date(2026, 10, 1)
    while day <= date(2026, 11, 30):
        if day != date(2026, 11, 15):
            lines.append(f"{day.isoformat()},{100 + day.day}.00")
        day += timedelta(days=1)
    ctx = from_csv("\n".join(lines) + "\n", {"sales_amount": "revenue"})
    result = call(
        "outlier_check",
        ctx,
        metric=SALES,
        grain="day",
        date_range={"start": "2026-11-15", "end": "2026-11-15"},
    )
    presented = present(result, locale, "CAD", {"day": "date"})  # type: ignore[arg-type]
    assert templated_answer(presented).headline == headline


@pytest.mark.parametrize(
    ("locale", "headline"),
    [
        (
            "en-CA",
            "No verdict for Dec 1–16, 2025: it covers only part of a month.",
        ),
        (
            "fr-CA",
            "Pas de verdict pour la période 1–16 déc. 2025 : elle ne couvre qu'une partie d'un "
            "mois.",
        ),
    ],
)
def test_part_of_a_month_gets_no_verdict(locale: str, headline: str) -> None:
    values = {date(2024, 1, 1) + timedelta(days=i): 50 + i % 5 for i in range(716)}
    frame = pd.DataFrame({"day": list(values), "units": list(values.values())})
    result = call(
        "outlier_check",
        manual(frame, {"day": "date", "units": "integer"}),
        metric={"column": "units", "agg": "sum"},
        grain="month",
        date_range={"start": "2025-12-01", "end": "2025-12-31"},
    )
    assert result.data["focus"]["reason"] == "partial_period"  # the data ends Dec 16
    presented = present(result, locale, "CAD", {"day": "date"})  # type: ignore[arg-type]
    answer = templated_answer(presented)
    assert answer.headline == headline
    assert check_grounding(answer.texts(), presented).ok
    assert verdict_problems(answer, presented) == ()


# ----- review findings (code review, 2026-12-16) -----


@pytest.mark.parametrize(
    "headline",
    [
        "No, Nov 30, 2026 wasn't unusual.",
        "Sales on Nov 30, 2026 were not at all unusual.",
        "Nothing stood out as unusual on Nov 30, 2026.",
        "Le 30 nov. 2026 n'était pas du tout inhabituel.",
    ],
)
def test_negations_are_read_as_no(headline: str) -> None:
    presented = demo_focus("2026-11-30", "2026-11-30")
    shown = presented.display.date_range or ""
    text = headline.replace("30 nov. 2026", shown)
    assert verdict_problems(answer(text, NOV_30), presented) == ()


def test_whether_asks_rather_than_says() -> None:
    values = {START + timedelta(days=i): 50 for i in range(10)}
    presented = small_focus(values, START + timedelta(days=9))
    text = "There is too little earlier data to say whether Jan 10, 2026 was unusual."
    assert verdict_problems(answer(text, "Compared with Jan 1–9, 2026."), presented) == ()


def test_the_history_may_be_named_by_its_first_and_last_dates() -> None:
    presented = demo_focus("2026-11-30", "2026-11-30")
    detail = "Compared with Nov 2, 2026 to Nov 29, 2026."
    assert verdict_problems(answer("No, Nov 30, 2026 was not unusual.", detail), presented) == ()
    one_end = "Compared with the days up to Nov 29, 2026."
    problems = verdict_problems(answer("No, Nov 30, 2026 was not unusual.", one_end), presented)
    assert [p.text for p in problems] == ["Nov 2–29, 2026"]


def test_the_model_is_given_the_comparison_period_to_copy() -> None:
    from app.ai.context import explanation_payload

    presented = demo_focus("2026-11-30", "2026-11-30", "fr-CA")
    assert explanation_payload(presented)["comparison_period"] == "2–29 nov. 2026"
    assert check_grounding(["Comparé à la période 2–29 nov. 2026."], presented).ok
    last_quarter = call(
        "outlier_check", demo(), metric=SALES, grain="day", date_range={"preset": "last_quarter"}
    )
    assert "comparison_period" not in explanation_payload(present(last_quarter, "en-CA", "CAD"))


def test_an_invented_first_day_of_a_range_is_refused() -> None:
    presented = demo_focus("2026-11-30", "2026-11-30")
    assert not check_grounding(["Compared with Nov 1–30, 2026."], presented).ok
