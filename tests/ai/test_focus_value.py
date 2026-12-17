"""The asked period's own value in an outlier_check focus answer (owner review, 2026-12-17):
"Sales on Nov 30, 2026 were $4,110.06" is grounded; a wrong value is not; a period with no
rows (or several asked periods) shows no value."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from app.ai.context import explanation_payload
from app.ai.grounding import check_grounding
from app.presentation.format import present
from app.presentation.templates import templated_answer
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo, manual

SALES = {"column": "sales_amount", "agg": "sum"}


def nov_30(locale: str = "en-CA", start: str = "2026-11-30") -> PresentedResult:
    result = call(
        "outlier_check",
        demo(),
        metric=SALES,
        grain="day",
        date_range={"start": start, "end": "2026-11-30"},
    )
    return present(result, locale, "CAD")


def test_the_model_sees_the_asked_day_value() -> None:
    assert explanation_payload(nov_30())["values"]["focus.value"] == "$4,110.06"


@pytest.mark.parametrize(
    ("locale", "right", "wrong"),
    [
        ("en-CA", "Sales on Nov 30, 2026 were $4,110.06.", "Sales on Nov 30, 2026 were $4,110.07."),
        (
            "fr-CA",
            "Les ventes du 30 nov. 2026 sont de 4\u00a0110,06\u00a0$.",
            "Les ventes du 30 nov. 2026 sont de 4\u00a0110,60\u00a0$.",
        ),
    ],
)
def test_the_right_value_is_grounded_and_a_wrong_one_is_not(
    locale: str, right: str, wrong: str
) -> None:
    presented = nov_30(locale)
    assert check_grounding([right], presented).ok
    assert not check_grounding([wrong], presented).ok


@pytest.mark.parametrize(
    ("locale", "detail"),
    [
        ("en-CA", "Nov 30, 2026: $4,110.06. Compared with Nov 2\u201329, 2026."),
        (
            "fr-CA",
            "30 nov. 2026 : 4\u00a0110,06\u00a0$. Compar\u00e9 \u00e0 la p\u00e9riode "
            "2\u201329 nov. 2026.",
        ),
    ],
)
def test_the_template_gives_the_value_then_the_history(locale: str, detail: str) -> None:
    presented = nov_30(locale)
    answer = templated_answer(presented)
    assert answer.details[0] == detail
    assert check_grounding(answer.texts(), presented).ok


def test_several_asked_days_show_no_single_value() -> None:
    presented = nov_30(start="2026-11-24")
    assert "focus.value" not in explanation_payload(presented)["values"]
    assert templated_answer(presented).details[0] == "Compared with Oct 27\u2013Nov 23, 2026."


def test_a_day_without_rows_shows_no_value() -> None:
    start = date(2026, 1, 1)
    days = [start + timedelta(days=i) for i in range(40) if i != 35]
    frame = pd.DataFrame({"day": days, "units": [50 + i % 3 for i in range(len(days))]})
    ctx = manual(frame, {"day": "date", "units": "integer"})
    asked = (start + timedelta(days=35)).isoformat()
    result = call(
        "outlier_check",
        ctx,
        metric={"column": "units", "agg": "sum"},
        grain="day",
        date_range={"start": asked, "end": asked},
    )
    presented = present(result, "en-CA", "CAD", {"day": "date"})
    assert "focus.value" not in presented.display.values
    answer = templated_answer(presented)
    assert answer.headline == "No data was recorded for Feb 5, 2026."
    assert not any(d.startswith("Feb 5, 2026:") for d in answer.details)
