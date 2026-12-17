"""outlier_check on one short asked period: compared with the history before it (focus).

The demo expectations were computed separately with plain pandas (daily sums of sales_amount,
IQR with k = 1.5 on the 28 days before the asked period, asked days excluded) and match the
owner's own calculation (2026-12-16).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd
import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.analytics.helpers import call, demo, manual

SALES = {"column": "sales_amount", "agg": "sum"}
UNITS = {"column": "units", "agg": "sum"}


def focus(start: str, end: str, **kwargs: Any) -> Any:
    return call(
        "outlier_check",
        demo(),
        metric=SALES,
        grain="day",
        date_range={"start": start, "end": end},
        **kwargs,
    )


def test_nov_30_against_nov_2_to_29_is_not_unusual_and_nov_27_is_flagged_in_the_history() -> None:
    data = focus("2026-11-30", "2026-11-30").data
    assert round(data["bounds"]["upper"], 2) == 13291.91
    assert round(data["focus"].pop("value"), 2) == 4110.06  # the asked day's own sales
    assert data["focus"] == {
        "start": "2026-11-30",
        "end": "2026-11-30",
        "unusual": False,
        "reason": None,
        "periods_asked": 1,
        "periods_checked": 1,
        "rows_used": 24,  # Nov 30 only; the history has its own count
    }
    assert data["baseline"] == {
        "start": "2026-11-02",
        "end": "2026-11-29",
        "n": 28,
        "rows_used": 1070,
    }
    assert [
        (r["key"], round(r["value"], 2), r["direction"], r["asked"]) for r in data["flagged"]
    ] == [("2026-11-27", 13431.17, "high", False)]


def test_nov_24_to_30_against_oct_27_to_nov_23_flags_only_nov_27_high() -> None:
    data = focus("2026-11-24", "2026-11-30").data
    assert round(data["bounds"]["upper"], 2) == 10983.61
    assert data["focus"]["unusual"] is True and data["focus"]["periods_checked"] == 7
    assert "value" not in data["focus"]  # several asked periods: no single value
    assert data["baseline"] == {
        "start": "2026-10-27",
        "end": "2026-11-23",
        "n": 28,
        "rows_used": 997,
    }
    assert [
        (r["key"], round(r["value"], 2), r["direction"], r["asked"]) for r in data["flagged"]
    ] == [("2026-11-27", 13431.17, "high", True)]


def test_the_same_day_can_change_verdict_with_its_history() -> None:
    # The history decides: the asked days never set their own limits.
    one = focus("2026-11-27", "2026-11-27").data
    assert one["baseline"]["start"] == "2026-10-30" and one["focus"]["unusual"] is True


def test_long_periods_and_dimensions_keep_the_plain_rule() -> None:
    long = focus("2026-11-01", "2026-11-28").data  # 28 days: not short
    assert "focus" not in long and "baseline" not in long
    full = call("outlier_check", demo(), metric=SALES, grain="day", date_range={"preset": "full"})
    assert "focus" not in full.data
    by_product = call(
        "outlier_check",
        demo(),
        metric=SALES,
        dimension="product_name",
        date_range={"start": "2026-11-30", "end": "2026-11-30"},
    )
    assert "focus" not in by_product.data


def days_frame(values: dict[date, int]) -> Any:
    frame = pd.DataFrame({"day": list(values), "units": list(values.values())})
    return manual(frame, {"day": "date", "units": "integer"})


START = date(2026, 1, 1)


def run_focus(ctx: Any, start: date, end: date, grain: str = "day") -> Any:
    return call(
        "outlier_check",
        ctx,
        metric=UNITS,
        grain=grain,
        date_range={"start": start.isoformat(), "end": end.isoformat()},
    )


def test_a_day_without_rows_inside_the_data_gets_no_verdict() -> None:
    values = {START + timedelta(days=i): 50 + i % 3 for i in range(40) if i != 35}
    data = run_focus(
        days_frame(values), START + timedelta(days=35), START + timedelta(days=35)
    ).data
    assert data["focus"]["unusual"] is None and data["focus"]["reason"] == "no_rows"
    assert data["focus"]["periods_checked"] == 0
    assert "value" not in data["focus"]


def test_some_asked_days_without_rows_are_counted() -> None:
    values = {START + timedelta(days=i): 50 + i % 3 for i in range(40) if i not in (33, 34)}
    data = run_focus(
        days_frame(values), START + timedelta(days=30), START + timedelta(days=36)
    ).data
    assert (data["focus"]["periods_asked"], data["focus"]["periods_checked"]) == (7, 5)


def test_too_little_history_gives_no_verdict_and_says_how_much() -> None:
    values = {START + timedelta(days=i): 50 + i % 3 for i in range(10)}
    result = run_focus(days_frame(values), START + timedelta(days=9), START + timedelta(days=9))
    assert result.data["focus"]["unusual"] is None
    assert result.data["focus"]["reason"] == "too_little_history"
    assert result.data["baseline"] == {
        "start": "2026-01-01",
        "end": "2026-01-09",
        "n": 9,
        "rows_used": 9,
    }
    assert result.data["bounds"] is None
    assert [(w.code, w.count) for w in result.warnings] == [("too_few_values", 9)]


def test_no_history_at_all() -> None:
    values = {START + timedelta(days=i): 50 for i in range(5)}
    data = run_focus(days_frame(values), START, START).data
    assert data["baseline"] == {"start": None, "end": None, "n": 0, "rows_used": 0}
    assert data["focus"]["reason"] == "too_little_history"


def test_weeks_use_twelve_weeks_before_and_four_periods_as_the_limit() -> None:
    values = {START + timedelta(days=i): 50 + i % 5 for i in range(200)}
    ctx = days_frame(values)
    asked = date(2026, 6, 1)  # a Monday
    data = run_focus(ctx, asked, asked + timedelta(days=13), "week").data
    assert data["baseline"]["start"] == "2026-03-09" and data["baseline"]["end"] == "2026-05-31"
    assert data["baseline"]["n"] == 12 and data["focus"]["periods_asked"] == 2
    four_weeks = run_focus(ctx, asked, asked + timedelta(days=27), "week").data
    assert "focus" not in four_weeks


def test_months_and_quarters() -> None:
    values = {date(2023, 1, 1) + timedelta(days=i): 50 + i % 5 for i in range(1100)}
    ctx = days_frame(values)
    month = run_focus(ctx, date(2025, 6, 1), date(2025, 6, 30), "month").data
    assert month["baseline"] == {
        "start": "2024-06-01",
        "end": "2025-05-31",
        "n": 12,
        "rows_used": 365,
    }
    quarter = run_focus(ctx, date(2025, 7, 1), date(2025, 9, 30), "quarter").data
    assert quarter["baseline"] == {
        "start": "2023-07-01",
        "end": "2025-06-30",
        "n": 8,
        "rows_used": 731,
    }


@given(
    asked=st.integers(min_value=0, max_value=59),
    length=st.integers(min_value=1, max_value=27),
    spike=st.integers(min_value=0, max_value=59),
)
def test_asked_days_never_set_their_own_limits(asked: int, length: int, spike: int) -> None:
    values = {START + timedelta(days=i): 50 + i % 4 + (500 if i == spike else 0) for i in range(60)}
    first = START + timedelta(days=asked)
    last = min(first + timedelta(days=length - 1), START + timedelta(days=59))
    data = run_focus(days_frame(values), first, last).data
    baseline = data["baseline"]
    if baseline["end"] is not None:
        assert baseline["end"] == (first - timedelta(days=1)).isoformat()
        assert baseline["start"] >= START.isoformat()
    keys = {r["key"]: r["asked"] for r in data["flagged"]}
    assert all(
        asked_flag == (first.isoformat() <= key <= last.isoformat())
        for key, asked_flag in keys.items()
    )
    if data["focus"]["unusual"] is not None:
        assert data["focus"]["unusual"] == any(keys.values())
    if data["bounds"] is not None and first <= START + timedelta(days=spike) <= last:
        assert data["focus"]["unusual"] is True


@pytest.mark.parametrize("grain", ["day", "week"])
def test_filters_apply_to_the_history_too(grain: str) -> None:
    days = [START + timedelta(days=i) for i in range(60)]
    frame = pd.DataFrame(
        {"day": days * 2, "shop": ["a"] * 60 + ["b"] * 60, "units": [50] * 60 + [9000] * 60}
    )
    ctx = manual(frame, {"day": "date", "shop": "category", "units": "integer"})
    result = call(
        "outlier_check",
        ctx,
        metric=UNITS,
        grain=grain,
        filters=[{"column": "shop", "op": "eq", "value": "a"}],
        date_range={"start": "2026-02-25", "end": "2026-02-25"},
    )
    # Shop b (9,000 a day) is filtered out of the history as well: 50 a day, 350 a week.
    assert result.data["bounds"]["upper"] == (50 if grain == "day" else 350)


def test_part_of_a_week_or_month_gets_no_verdict() -> None:
    values = {START + timedelta(days=i): 50 + i % 5 for i in range(200)}
    ctx = days_frame(values)
    wednesday = date(2026, 6, 3)
    data = run_focus(ctx, wednesday, wednesday + timedelta(days=4), "week").data
    assert data["focus"]["unusual"] is None and data["focus"]["reason"] == "partial_period"
    month = run_focus(ctx, date(2026, 7, 1), date(2026, 7, 31), "month").data  # data ends Jul 19
    assert month["focus"]["reason"] == "partial_period"


def test_the_history_holds_whole_periods_only() -> None:
    # The data starts on a Thursday: that first, short week is left out of the history.
    values = {START + timedelta(days=i): 50 + i % 5 for i in range(60)}
    data = run_focus(days_frame(values), date(2026, 2, 23), date(2026, 3, 1), "week").data
    assert data["baseline"]["start"] == "2026-01-05"


def test_one_asked_week_with_rows_has_its_value() -> None:
    values = {START + timedelta(days=i): 50 for i in range(200)}
    asked = date(2026, 6, 1)  # a Monday
    data = run_focus(days_frame(values), asked, asked + timedelta(days=6), "week").data
    assert data["focus"]["value"] == 350
    two = run_focus(days_frame(values), asked, asked + timedelta(days=13), "week").data
    assert "value" not in two["focus"]


@given(
    asked=st.integers(min_value=0, max_value=59),
    length=st.integers(min_value=1, max_value=27),
    gap=st.integers(min_value=1, max_value=58),  # a day without rows inside the data: the
    # first and last days stay, so every asked day is within the data (CI found gap=0)
)
def test_the_two_row_counts_add_up_to_the_rows_used(asked: int, length: int, gap: int) -> None:
    values = {START + timedelta(days=i): 50 + i % 4 for i in range(60) if i != gap}
    first = START + timedelta(days=asked)
    last = min(first + timedelta(days=length - 1), START + timedelta(days=59))
    result = run_focus(days_frame(values), first, last)
    data = result.data
    assert data["focus"]["rows_used"] + data["baseline"]["rows_used"] == result.row_count_used
