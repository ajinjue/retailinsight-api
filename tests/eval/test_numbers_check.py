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
