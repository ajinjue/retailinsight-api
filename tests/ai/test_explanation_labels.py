"""Owner review, 2026-12-17: an outlier_check focus answer counts the rows of each side (never
the combined 1,322), and answers may name columns raw ("sales_amount") or readable ("sales
amount"), names with digits included; near misses still fail."""

from __future__ import annotations

from datetime import date, timedelta
from functools import cache

import pandas as pd
import pytest

from app.ai.grounding import check_grounding
from app.presentation.format import present
from app.presentation.templates import templated_answer
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo, manual

SALES = {"column": "sales_amount", "agg": "sum"}


@cache
def week(locale: str = "en-CA") -> PresentedResult:
    result = call(
        "outlier_check",
        demo(),
        metric=SALES,
        grain="day",
        date_range={"start": "2026-11-24", "end": "2026-11-30"},
    )
    return present(result, locale, "CAD")  # type: ignore[arg-type]


def problems(text: str, result: PresentedResult) -> list[str]:
    return [p.text for p in check_grounding([text], result).problems]


# ----- row counts of a focus -----


def test_each_side_row_count_is_grounded() -> None:
    text = "Summed daily sales amount over 325 rows, compared with 997 rows before."
    assert problems(text, week()) == []


@pytest.mark.parametrize(
    ("text", "rejected"),
    [
        ("Summed daily sales amount over the 7 days, using 1,322 rows.", ["1,322"]),
        ("Based on 326 rows.", ["326"]),
        ("Based on 998 earlier rows.", ["998"]),
    ],
)
def test_the_combined_count_and_near_misses_are_rejected(text: str, rejected: list[str]) -> None:
    assert problems(text, week()) == rejected


@pytest.mark.parametrize(
    ("locale", "detail"),
    [
        ("en-CA", "Based on 325 rows for this period and 997 for the comparison period."),
        (
            "fr-CA",
            "Calculé sur 325 lignes pour cette période et 997 pour la période de comparaison.",
        ),
    ],
)
def test_the_template_uses_each_side_count(locale: str, detail: str) -> None:
    answer = templated_answer(week(locale))
    assert detail in answer.details
    assert not any("1,322" in d or "1 322" in d for d in answer.details)
    assert check_grounding(answer.texts(), week(locale)).ok


def test_other_templates_keep_the_rows_used() -> None:
    result = present(call("aggregate_metric", demo(), metric=SALES), "en-CA", "CAD")
    assert templated_answer(result).details[-1].startswith("Based on ")
    assert " for the comparison period" not in " ".join(templated_answer(result).details)


# ----- column names, raw and readable -----


@cache
def by_store() -> PresentedResult:
    result = call(
        "group_by_dimension",
        demo(),
        metric=SALES,
        dimension="store_location",
        filters=[{"column": "sales_channel", "op": "eq", "value": "Online"}],
    )
    return present(result, "en-CA", "CAD")


@pytest.mark.parametrize(
    "text",
    [
        "Total sales_amount by store_location for sales_channel Online.",
        "Total sales amount by store location for sales channel Online.",
    ],
)
def test_raw_and_readable_names_are_both_accepted(text: str) -> None:
    assert problems(text, by_store()) == []


@cache
def digits() -> PresentedResult:
    start = date(2026, 1, 1)
    frame = pd.DataFrame(
        {
            "day": [start + timedelta(days=i) for i in range(8)],
            "region_2024": ["North", "South"] * 4,
            "units_2024": [5, 7, 6, 8, 5, 9, 6, 7],
        }
    )
    ctx = manual(frame, {"day": "date", "region_2024": "category", "units_2024": "integer"})
    result = call(
        "group_by_dimension",
        ctx,
        metric={"column": "units_2024", "agg": "sum"},
        dimension="region_2024",
    )
    return present(result, "en-CA", "CAD", {"day": "date"})


@pytest.mark.parametrize(
    "text",
    [
        "Total units_2024 by region_2024: North leads.",
        "Total units 2024 by region 2024: North leads.",
    ],
)
def test_names_with_digits_raw_and_readable(text: str) -> None:
    assert problems(text, digits()) == []


@pytest.mark.parametrize(
    ("text", "rejected"),
    [
        ("Total units 2025 by region 2024.", ["2025"]),
        ("Total units_2024 by region 2023.", ["2023"]),
        ("Total units 20245 by region 2024.", ["20245"]),
    ],
)
def test_near_miss_names_with_digits_still_fail(text: str, rejected: list[str]) -> None:
    assert problems(text, digits()) == rejected
