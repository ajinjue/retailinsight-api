"""A monthly, quarterly or yearly series is shown to the explanation call with each period's
name ("December 2025"), not its first day (owner decision 2026-12-23: the live E06 answer said
"December 1, 2025 has the highest value" for a whole month). Users' display strings are
unchanged."""

from __future__ import annotations

from functools import cache

import pytest

from app.ai.context import explanation_payload
from app.ai.grounding import check_grounding
from app.presentation.format import present
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo


@cache
def series(grain: str, locale: str) -> PresentedResult:
    ctx = demo()
    types = {c.column_name: c.inferred_type for c in ctx.data.columns}
    result = call(
        "time_series_summary", ctx, metric={"agg": "sum", "column": "sales_amount"}, grain=grain
    )
    return present(result, locale, "CAD", types)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("grain", "locale", "first", "peak"),
    [
        ("month", "en-CA", "June 2025", "December 2025"),
        ("month", "fr-CA", "juin 2025", "décembre 2025"),
        ("quarter", "en-CA", "Q2 2025", "Q4 2025"),
        ("quarter", "fr-CA", "T2 2025", "T4 2025"),
    ],
)
def test_whole_periods_are_named_for_the_explanation(
    grain: str, locale: str, first: str, peak: str
) -> None:
    shown = series(grain, locale)
    payload = explanation_payload(shown)
    assert payload["table"]["rows"][0][0] == first
    assert payload["values"]["summary.max_period"] == peak
    # Users still see the first day in the table and the chart.
    assert shown.display.table is not None
    assert shown.display.table.rows[0][0] != first


def test_weeks_and_days_keep_their_dates() -> None:
    shown = series("week", "en-CA")
    assert explanation_payload(shown)["table"]["rows"][0][0] == shown.display.table.rows[0][0]  # type: ignore[union-attr]


def test_grounding_accepts_the_month_name_and_the_first_day() -> None:
    shown = series("month", "en-CA")
    for text in (
        "December 2025 sells best, at $237,140.97.",
        "Dec 1, 2025 has the highest value at $237,140.97.",
    ):
        assert check_grounding([text], shown).problems == ()
