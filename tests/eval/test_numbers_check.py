"""eval/numbers_check.py: the independent number check (grounding, formatting, the fact)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from eval import numbers_check
from eval.numbers_check import check_numbers, cores, value

NNBSP = " "
NBSP = " "


def kpi(value_text: str, locale: str = "en-CA", rows: int = 1172) -> dict[str, Any]:
    return {
        "tool_name": "aggregate_metric",
        "row_count_used": rows,
        "data": {"value": 185445.03},
        "date_range": {"start": "2026-10-01", "end": "2026-10-31", "anchor_date": "2026-11-30"},
        "display": {
            "locale": locale,
            "values": {"value": value_text},
            "kpi": {"value": value_text},
            "date_range": "Oct 1–31, 2026" if locale == "en-CA" else "1–31 oct. 2026",
        },
    }


def ranked(locale: str = "en-CA") -> dict[str, Any]:
    sep = "," if locale == "en-CA" else NBSP
    return {
        "tool_name": "top_bottom_n",
        "row_count_used": 19883,
        "data": {},
        "display": {
            "locale": locale,
            "values": {"groups": "120"},
            "table": {
                "columns": ["rank", "key", "value", "rows"],
                "rows": [["1", "Electric Kettle", f"$247{sep}513.35", "1,334"]],
            },
        },
    }


def test_it_never_imports_the_apps_grounding_check() -> None:
    tree = ast.parse(Path(numbers_check.__file__).read_text(encoding="utf-8"))
    names = {
        n.module if isinstance(n, ast.ImportFrom) else a.name
        for n in ast.walk(tree)
        if isinstance(n, ast.Import | ast.ImportFrom)
        for a in n.names
    }
    assert not any(name and "grounding" in name for name in names)


def test_a_correct_en_ca_answer_is_grounded_formatted_and_states_the_value() -> None:
    texts = ["Total sales were $185,445.03 in Oct 1–31, 2026.", "Based on 1,172 rows."]
    report = check_numbers(texts, kpi("$185,445.03"))
    assert report.grounded and report.formatted and report.states_fact


def test_an_invented_number_is_ungrounded() -> None:
    report = check_numbers(["Sales were $190,000.00."], kpi("$185,445.03"))
    assert report.ungrounded == ["190,000.00"] and report.states_fact is False


def test_the_right_value_in_the_wrong_locale_is_grounded_but_not_formatted() -> None:
    fr = kpi(f"185{NBSP}445,03{NBSP}$", "fr-CA")
    good = check_numbers([f"Le total est de 185{NBSP}445,03{NBSP}$."], fr)
    assert good.grounded and good.formatted and good.states_fact
    # A thin or narrow space instead of the no-break space is the same grouping.
    spaced = check_numbers([f"Le total est de 185{NNBSP}445,03 $."], fr)
    assert spaced.formatted
    # en-CA separators in a fr-CA answer: not a French number at all.
    wrong = check_numbers(["Le total est de 185,445.03 $."], fr)
    assert not wrong.grounded and not wrong.formatted


def test_counts_are_formatted_in_the_business_locale() -> None:
    fr = kpi(f"185{NBSP}445,03{NBSP}$", "fr-CA", rows=19883)
    assert check_numbers([f"Sur 19{NBSP}883 lignes."], fr).formatted
    assert not check_numbers(["Sur 19,883 lignes."], fr).formatted


def test_a_ranking_answer_must_name_the_first_item() -> None:
    assert check_numbers(["Electric Kettle leads with $247,513.35."], ranked()).states_fact
    assert not check_numbers(["Wireless Mouse leads."], ranked()).states_fact


def test_numbers_from_the_question_and_iso_dates_from_the_data() -> None:
    presented = kpi("$185,445.03")
    presented["data"] = {"value": 185445.03, "start": "2026-10-01"}
    report = check_numbers(["Top 5 since 2026-10-01: $185,445.03."], presented, "Top 5 products")
    assert report.grounded
    assert not check_numbers(["Since 2025-01-01."], presented).grounded


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Q3 and v2 are labels", []),
        (f"1{NBSP}234,5 and 2,000", ["1 234,5", "2,000"]),
        ("from 2025 to 2026", ["2025", "2026"]),
    ],
)
def test_cores(text: str, expected: list[str]) -> None:
    assert cores(text) == expected


def test_values_follow_the_locale() -> None:
    assert value("1,234.50", "en-CA") == value("1 234,50", "fr-CA")
    assert value("1 234,50", "en-CA") is None
    assert value("1.234", "fr-CA") is None


# ----- scoring version 2: groups not shown, days inside matching dates -----


def top5(groups: str = "120") -> dict[str, Any]:
    rows = [[str(i), f"P{i}", f"${i},000.00", "1"] for i in range(1, 6)]
    return {
        "tool_name": "top_bottom_n",
        "row_count_used": 19883,
        "data": {},
        "display": {
            "locale": "en-CA",
            "values": {"groups": groups},
            "table": {"columns": ["rank", "key", "value", "rows"], "rows": rows},
        },
    }


def test_the_groups_not_shown_are_accepted() -> None:
    assert check_numbers(["The other 115 products are not shown."], top5()).grounded


@pytest.mark.parametrize("wrong", ["116", "114", "125"])
def test_a_wrong_count_of_groups_not_shown_still_fails(wrong: str) -> None:
    report = check_numbers([f"The other {wrong} products are not shown."], top5())
    assert report.ungrounded == [wrong]


def test_the_groups_not_shown_in_fr_ca() -> None:
    fr = top5("1\u00a0200")
    fr["display"]["locale"] = "fr-CA"
    assert check_numbers(["Les 1\u00a0195 autres produits."], fr).grounded
    assert not check_numbers(["Les 1\u00a0196 autres produits."], fr).grounded


def weekly() -> dict[str, Any]:
    """A weekly series over Q3 2026, anchored on Nov 30, 2026."""
    return {
        "tool_name": "time_series_summary",
        "row_count_used": 3385,
        "anchor_date": "2026-11-30",
        "date_range": {"start": "2026-07-01", "end": "2026-09-30", "anchor_date": "2026-11-30"},
        "data": {"rows": [{"period_start": "2026-07-20", "value": 1.0}]},
        "display": {
            "locale": "en-CA",
            "values": {"summary.mean": "$37,527.25"},
            "date_range": "Jul 1\u2013Sep 30, 2026",
        },
    }


@pytest.mark.parametrize(
    "text",
    [
        "The week of Jul 1\u20135, 2026 is a partial period.",
        "The week of Sep 28\u201330, 2026 is a partial period.",
        "Based on the anchor date Nov 30, 2026.",
        "The Aug 10 week was high.",
        "From Jul 1 to Sep 30, 2026, the mean was $37,527.25.",
    ],
)
def test_day_numbers_inside_matching_dates_are_accepted(text: str) -> None:
    assert check_numbers([text], weekly()).grounded


@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("The week of Dec 7\u201312, 2026 was quiet.", "Dec 7\u201312, 2026"),  # outside
        ("The week of Jul 1\u20135, 2027 is partial.", "Jul 1\u20135, 2027"),  # another year
        ("Sales on Feb 29, 2026 were high.", "Feb 29, 2026"),  # no such day
        ("The week of Oct 6, 2026 was quiet.", "Oct 6, 2026"),  # after the period
    ],
)
def test_wrong_dates_still_fail(text: str, bad: str) -> None:
    """Scoring version 3: a date that does not match fails as a whole date."""
    report = check_numbers([text], weekly())
    assert not report.grounded and bad in report.ungrounded


def test_french_dates_inside_the_period() -> None:
    fr = weekly()
    fr["display"]["locale"] = "fr-CA"
    fr["display"]["values"] = {"summary.mean": "37\u00a0527,25\u00a0$"}
    fr["display"]["date_range"] = "1 juill. \u2013 30 sept. 2026"
    assert check_numbers(["La semaine du 1\u20135 juill. 2026 est partielle."], fr).grounded
    assert check_numbers(["Date d'ancrage : 30 nov. 2026."], fr).grounded
    late = check_numbers(["La semaine du 7\u201312 d\u00e9c. 2026 est calme."], fr)
    assert not late.grounded and "7–12 déc. 2026" in late.ungrounded


# ----- scoring version 3: a date that does not match always fails -----


def s12_like() -> dict[str, Any]:
    """A ranking over the whole demo period whose cells hold 5 and 30 (rank 5, 30 rows)."""
    rows = [[str(i), f"P{i}", f"${i},000.00", "30"] for i in range(1, 6)]
    return {
        "tool_name": "top_bottom_n",
        "row_count_used": 19883,
        "anchor_date": "2026-11-30",
        "date_range": {"start": "2025-06-01", "end": "2026-11-30", "anchor_date": "2026-11-30"},
        "data": {},
        "display": {
            "locale": "en-CA",
            "values": {"groups": "120"},
            "table": {"columns": ["rank", "key", "value", "rows"], "rows": rows},
            "date_range": "Jun 1, 2025–Nov 30, 2026",
        },
    }


@pytest.mark.parametrize("date_text", ["Dec 5, 2026", "Feb 30, 2026"])
def test_a_wrong_date_fails_even_when_its_numbers_appear_elsewhere(date_text: str) -> None:
    """Scoring version 2 let these pass for S12: 5, 30 and 2026 are all in the result."""
    report = check_numbers([f"P1 led on {date_text}."], s12_like())
    assert not report.grounded and date_text in report.ungrounded


def test_dates_inside_the_result_still_pass() -> None:
    assert check_numbers(["P1 led from Jun 1, 2025 to Nov 30, 2026."], s12_like()).grounded


@pytest.mark.parametrize("text", ["Marketplace 12 orders.", "Decor 4 items.", "Mayor 3."])
def test_words_starting_like_a_month_are_not_dates(text: str) -> None:
    report = check_numbers([text], s12_like())
    assert not any(" " in bad for bad in report.ungrounded)  # never a whole "date"


def test_a_written_date_from_the_question_may_be_repeated() -> None:
    question = "How did P1 do on Dec 5, 2026?"
    assert check_numbers(["On Dec 5, 2026, P1 led."], s12_like(), question).grounded
    assert not check_numbers(["On Dec 6, 2026, P1 led."], s12_like(), question).grounded
