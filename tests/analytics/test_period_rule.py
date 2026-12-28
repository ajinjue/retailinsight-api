"""The last-month rule (owner decision 2026-12-16), the comparison periods and compare_periods.

With anchor="data" the anchor is the latest date in the data: when it is the last day of a
month, last_month is that month (last_quarter: the quarter, on its last day); otherwise the
previous full one. anchor="today" keeps the previous full month. No other preset changes.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
import pytest

from app.analytics.contract import ToolContext
from app.analytics.params import (
    DatasetContext,
    DateRange,
    ParameterError,
    resolve_date_range,
)
from app.analytics.periods import calendar_periods, comparison_periods
from app.analytics.registry import run_tool
from app.analytics.tools.compare_periods import SAME_DATA, SAME_PERIODS
from app.schemas.datasets import DatasetColumn
from tests.analytics.helpers import call, demo


def dated(first: date, last: date, value: float = 1.0) -> DatasetContext:
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    frame = pd.DataFrame({"day": pd.to_datetime(days), "sales": [value] * len(days)})
    columns = [
        DatasetColumn(
            position=i,
            column_name=name,
            source_name=name,
            inferred_type=kind,
            suggested_role=role,
            role_confidence=0.95,
            needs_confirmation=False,
            confirmed_role=None,
            description=None,
            unit=None,
        )
        for i, (name, kind, role) in enumerate(
            [("day", "date", "date"), ("sales", "decimal", "revenue")]
        )
    ]
    return DatasetContext(columns=columns, frame=frame)


def period(ctx: DatasetContext, preset: str, **kwargs: Any) -> tuple[date, date]:
    resolved = resolve_date_range(DateRange(preset=preset), ctx, **kwargs)
    return resolved.period_start, resolved.period_end


# ----- last_month and last_quarter -----


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        (date(2026, 11, 30), (date(2026, 11, 1), date(2026, 11, 30))),  # month end: that month
        (date(2026, 11, 15), (date(2026, 10, 1), date(2026, 10, 31))),  # mid-month
        (date(2026, 11, 29), (date(2026, 10, 1), date(2026, 10, 31))),  # the day before
        (date(2024, 2, 29), (date(2024, 2, 1), date(2024, 2, 29))),  # leap-year month end
        (date(2024, 2, 28), (date(2024, 1, 1), date(2024, 1, 31))),  # not the end in 2024
        (date(2026, 2, 28), (date(2026, 2, 1), date(2026, 2, 28))),  # the end in 2026
        (date(2026, 1, 15), (date(2025, 12, 1), date(2025, 12, 31))),  # December to January
        (date(2025, 12, 31), (date(2025, 12, 1), date(2025, 12, 31))),  # the year's last day
    ],
)
def test_last_month(last: date, expected: tuple[date, date]) -> None:
    assert period(dated(date(2023, 1, 1), last), "last_month") == expected


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        (date(2026, 9, 30), (date(2026, 7, 1), date(2026, 9, 30))),  # quarter end: that one
        (date(2026, 11, 30), (date(2026, 7, 1), date(2026, 9, 30))),  # month end, mid-quarter
        (date(2026, 9, 29), (date(2026, 4, 1), date(2026, 6, 30))),  # the day before
        (date(2026, 1, 31), (date(2025, 10, 1), date(2025, 12, 31))),  # across the year
        (date(2025, 12, 31), (date(2025, 10, 1), date(2025, 12, 31))),
    ],
)
def test_last_quarter(last: date, expected: tuple[date, date]) -> None:
    assert period(dated(date(2025, 1, 1), last), "last_quarter") == expected


def test_anchor_today_on_a_month_end_keeps_the_previous_month() -> None:
    """Today is not finished, so last_month is never today's month."""
    ctx = dated(date(2025, 1, 1), date(2026, 12, 31))
    now = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)  # 13:00 in Toronto, still Nov 30
    resolved = resolve_date_range(
        DateRange(preset="last_month"), ctx, anchor="today", time_zone="America/Toronto", now=now
    )
    assert (resolved.anchor_date, resolved.period_start, resolved.period_end) == (
        date(2026, 11, 30),
        date(2026, 10, 1),
        date(2026, 10, 31),
    )
    quarter = resolve_date_range(
        DateRange(preset="last_quarter"),
        ctx,
        anchor="today",
        now=datetime(2026, 9, 30, 15, tzinfo=UTC),
    )
    assert (quarter.period_start, quarter.period_end) == (date(2026, 4, 1), date(2026, 6, 30))


@pytest.mark.parametrize(
    ("preset", "expected"),
    [
        ("month_to_date", (date(2026, 11, 1), date(2026, 11, 30))),
        ("year_to_date", (date(2026, 1, 1), date(2026, 11, 30))),
        ("last_30_days", (date(2026, 11, 1), date(2026, 11, 30))),
        ("last_7_days", (date(2026, 11, 24), date(2026, 11, 30))),
    ],
)
def test_other_presets_do_not_change(preset: str, expected: tuple[date, date]) -> None:
    assert period(dated(date(2025, 1, 1), date(2026, 11, 30)), preset) == expected


def test_last_month_on_the_demo_data() -> None:
    result = call(
        "aggregate_metric",
        demo(),
        metric={"column": "sales_amount", "agg": "sum"},
        date_range={"preset": "last_month"},
    )
    assert result.date_range is not None
    assert (result.date_range.start, result.date_range.end) == (
        date(2026, 11, 1),
        date(2026, 11, 30),
    )
    assert result.row_count_used == 1131
    assert result.data["value"] == pytest.approx(181212.17, abs=1e-6)


# ----- the comparison periods -----


def spans(anchor: date) -> dict[str, tuple[date, date]]:
    return calendar_periods(anchor, anchor_mode="data")


def test_periods_at_a_month_end() -> None:
    p = spans(date(2026, 11, 30))
    assert p["previous_month_same_days"] == (date(2026, 10, 1), date(2026, 10, 31))
    assert p["month_before_last_month"] == (date(2026, 10, 1), date(2026, 10, 31))
    assert p["last_month_a_year_earlier"] == (date(2025, 11, 1), date(2025, 11, 30))
    assert p["this_quarter_so_far"] == (date(2026, 10, 1), date(2026, 11, 30))
    assert p["previous_quarter_same_days"] == (date(2026, 7, 1), date(2026, 8, 31))
    assert p["last_quarter_a_year_earlier"] == (date(2025, 7, 1), date(2025, 9, 30))


def test_periods_mid_month_keep_the_same_day_span() -> None:
    p = spans(date(2026, 11, 15))
    assert p["previous_month_same_days"] == (date(2026, 10, 1), date(2026, 10, 15))
    assert p["month_before_last_month"] == (date(2026, 9, 1), date(2026, 9, 30))
    assert p["last_month_a_year_earlier"] == (date(2025, 10, 1), date(2025, 10, 31))
    assert p["previous_quarter_same_days"] == (date(2026, 7, 1), date(2026, 8, 15))


@pytest.mark.parametrize(
    ("anchor", "february_end"),
    [(date(2026, 3, 30), date(2026, 2, 28)), (date(2028, 3, 30), date(2028, 2, 29))],
)
def test_mar_30_against_february_is_limited_to_the_shorter_month(
    anchor: date, february_end: date
) -> None:
    before = spans(anchor)["previous_month_same_days"]
    assert before == (date(anchor.year, 2, 1), february_end)


def test_a_quarter_end_compares_whole_quarters() -> None:
    p = spans(date(2026, 9, 30))
    assert p["previous_quarter_same_days"] == (date(2026, 4, 1), date(2026, 6, 30))
    assert p["last_quarter_a_year_earlier"] == (date(2025, 7, 1), date(2025, 9, 30))


def test_the_block_marks_periods_outside_the_data() -> None:
    ctx = dated(date(2026, 10, 10), date(2026, 11, 30))  # data starts mid-October
    block = comparison_periods(ctx)
    assert block is not None
    assert block["previous_month_same_days"] == "2026-10-01..2026-10-31 (partly outside the data)"
    assert block["last_month_a_year_earlier"] == "2025-11-01..2025-11-30 (no data)"
    assert block["this_quarter_so_far"].endswith("(partly outside the data)")


def test_the_block_uses_the_tools_anchor_setting() -> None:
    ctx = dated(date(2025, 1, 1), date(2026, 12, 31))
    now = datetime(2026, 11, 15, 15, tzinfo=UTC)
    block = comparison_periods(ctx, anchor="today", now=now)
    assert block is not None
    assert block["previous_month_same_days"] == "2026-10-01..2026-10-15"


def test_no_block_without_a_usable_date_column() -> None:
    frame = pd.DataFrame({"sales": [1.0, 2.0]})
    column = DatasetColumn(
        position=0,
        column_name="sales",
        source_name="sales",
        inferred_type="decimal",
        suggested_role="revenue",
        role_confidence=0.95,
        needs_confirmation=False,
        confirmed_role=None,
        description=None,
        unit=None,
    )
    assert comparison_periods(DatasetContext(columns=[column], frame=frame)) is None


# ----- the two comparison questions, through compare_periods -----

SALES = {"column": "sales", "agg": "sum"}


def compare(ctx: DatasetContext, a: dict[str, Any], b: dict[str, Any]) -> Any:
    return run_tool(
        "compare_periods", {"metric": SALES, "period_a": a, "period_b": b}, ToolContext(ctx)
    )


def _dates(side: dict[str, Any]) -> tuple[date, date]:
    return (date.fromisoformat(str(side["start"])), date.fromisoformat(str(side["end"])))


@pytest.mark.parametrize(
    ("last", "this_month", "month_before"),
    [
        (
            date(2026, 11, 30),
            (date(2026, 11, 1), date(2026, 11, 30)),
            (date(2026, 10, 1), date(2026, 10, 31)),
        ),
        (
            date(2026, 11, 15),
            (date(2026, 11, 1), date(2026, 11, 15)),
            (date(2026, 10, 1), date(2026, 10, 15)),
        ),
    ],
)
def test_this_month_against_last_month(
    last: date, this_month: tuple[date, date], month_before: tuple[date, date]
) -> None:
    ctx = dated(date(2025, 1, 1), last)
    start, end = calendar_periods(last, anchor_mode="data")["previous_month_same_days"]
    result = compare(
        ctx, {"preset": "month_to_date"}, {"start": start.isoformat(), "end": end.isoformat()}
    )
    assert _dates(result.data["period_a"]) == this_month
    assert _dates(result.data["period_b"]) == month_before


@pytest.mark.parametrize(
    ("last", "last_month", "a_year_earlier"),
    [
        (
            date(2026, 11, 30),
            (date(2026, 11, 1), date(2026, 11, 30)),
            (date(2025, 11, 1), date(2025, 11, 30)),
        ),
        (
            date(2026, 11, 15),
            (date(2026, 10, 1), date(2026, 10, 31)),
            (date(2025, 10, 1), date(2025, 10, 31)),
        ),
    ],
)
def test_last_month_against_the_same_month_last_year(
    last: date, last_month: tuple[date, date], a_year_earlier: tuple[date, date]
) -> None:
    ctx = dated(date(2025, 1, 1), last)
    start, end = calendar_periods(last, anchor_mode="data")["last_month_a_year_earlier"]
    result = compare(
        ctx, {"preset": "last_month"}, {"start": start.isoformat(), "end": end.isoformat()}
    )
    assert _dates(result.data["period_a"]) == last_month
    assert _dates(result.data["period_b"]) == a_year_earlier


def test_a_previous_period_starting_before_the_data_is_clipped_and_flagged() -> None:
    ctx = dated(date(2026, 10, 10), date(2026, 11, 30))
    result = compare(ctx, {"preset": "month_to_date"}, {"start": "2026-10-01", "end": "2026-10-31"})
    assert _dates(result.data["period_b"]) == (date(2026, 10, 10), date(2026, 10, 31))
    assert "partial_period" in {w.code for w in result.warnings}


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ({"preset": "month_to_date"}, {"preset": "last_month"}),  # both November at a month end
        ({"preset": "last_month"}, {"start": "2026-11-01", "end": "2026-11-30"}),
    ],
)
def test_a_period_compared_with_itself_is_refused(a: dict[str, Any], b: dict[str, Any]) -> None:
    ctx = dated(date(2025, 1, 1), date(2026, 11, 30))
    with pytest.raises(ParameterError) as caught:
        compare(ctx, a, b)
    assert caught.value.message == SAME_PERIODS


def test_overlapping_but_different_periods_are_allowed() -> None:
    ctx = dated(date(2025, 1, 1), date(2026, 11, 30))
    result = compare(ctx, {"preset": "last_30_days"}, {"start": "2026-11-15", "end": "2026-11-30"})
    assert _dates(result.data["period_b"]) == (date(2026, 11, 15), date(2026, 11, 30))


def test_different_periods_covering_the_same_data_are_refused_with_their_own_message() -> None:
    """With five days of data, the last 7 and the last 30 days hold the same rows."""
    ctx = dated(date(2026, 11, 26), date(2026, 11, 30))
    with pytest.raises(ParameterError) as caught:
        compare(ctx, {"preset": "last_7_days"}, {"preset": "last_30_days"})
    assert caught.value.message == SAME_DATA


def test_last_month_through_a_leap_february() -> None:
    assert period(dated(date(2024, 1, 1), date(2024, 3, 15)), "last_month") == (
        date(2024, 2, 1),
        date(2024, 2, 29),
    )


def _column(position: int, name: str, kind: str, role: str) -> DatasetColumn:
    return DatasetColumn(
        position=position,
        column_name=name,
        source_name=name,
        inferred_type=kind,
        suggested_role=role,
        role_confidence=0.95,
        needs_confirmation=False,
        confirmed_role=None,
        description=None,
        unit=None,
    )


def test_no_block_when_the_date_column_holds_no_dates() -> None:
    frame = pd.DataFrame({"day": [pd.NaT, pd.NaT], "sales": [1.0, 2.0]})
    columns = [_column(0, "day", "date", "date"), _column(1, "sales", "decimal", "revenue")]
    assert comparison_periods(DatasetContext(columns=columns, frame=frame)) is None


def test_no_block_when_two_date_columns_are_unconfirmed() -> None:
    days = pd.to_datetime(["2026-11-01", "2026-11-30"])
    frame = pd.DataFrame({"ordered": days, "shipped": days, "sales": [1.0, 2.0]})
    columns = [
        _column(0, "ordered", "date", "date"),
        _column(1, "shipped", "date", "date"),
        _column(2, "sales", "decimal", "revenue"),
    ]
    data = DatasetContext(columns=columns, frame=frame)
    with pytest.raises(ParameterError):  # the tools refuse too: which column holds the dates?
        resolve_date_range(DateRange(preset="last_month"), data)
    assert comparison_periods(data) is None


# ----- a month-end anchor matches a month end (not the same day number) -----


@pytest.mark.parametrize(
    ("anchor", "expected"),
    [
        (date(2026, 11, 30), (date(2026, 7, 1), date(2026, 8, 31))),  # the demo data
        (date(2026, 2, 28), (date(2025, 10, 1), date(2025, 11, 30))),
        (date(2024, 2, 29), (date(2023, 10, 1), date(2023, 11, 30))),
        (date(2026, 3, 30), (date(2025, 10, 1), date(2025, 12, 30))),  # not a month end
        (date(2026, 5, 31), (date(2026, 1, 1), date(2026, 2, 28))),  # limited to February
    ],
)
def test_previous_quarter_same_days(anchor: date, expected: tuple[date, date]) -> None:
    for mode in ("data", "today"):
        got = calendar_periods(anchor, anchor_mode=mode)["previous_quarter_same_days"]  # type: ignore[arg-type]
        assert got == expected, mode


@pytest.mark.parametrize(
    ("anchor", "expected"),
    [
        (date(2026, 11, 30), (date(2026, 10, 1), date(2026, 10, 31))),
        (date(2026, 3, 31), (date(2026, 2, 1), date(2026, 2, 28))),
        (date(2024, 2, 29), (date(2024, 1, 1), date(2024, 1, 31))),
        (date(2026, 4, 30), (date(2026, 3, 1), date(2026, 3, 31))),
        (date(2026, 3, 30), (date(2026, 2, 1), date(2026, 2, 28))),  # not a month end
        (date(2026, 11, 15), (date(2026, 10, 1), date(2026, 10, 15))),
    ],
)
def test_previous_month_same_days_in_both_anchor_modes(
    anchor: date, expected: tuple[date, date]
) -> None:
    """With anchor="today" a month-end day is not a finished month, but the span still ends
    on the previous month's last day (Nov 30 -> Oct 31, not Oct 30)."""
    for mode in ("data", "today"):
        got = calendar_periods(anchor, anchor_mode=mode)["previous_month_same_days"]  # type: ignore[arg-type]
        assert got == expected, mode


# ----- names that say what each period covers (after the v6 runs: F01) -----


@pytest.mark.parametrize(
    ("anchor", "expected"),
    [
        (date(2026, 11, 30), (date(2026, 4, 1), date(2026, 6, 30))),  # demo: F01's answer
        (date(2026, 9, 30), (date(2026, 4, 1), date(2026, 6, 30))),  # quarter end: Q3 -> Q2
        (date(2026, 2, 15), (date(2025, 7, 1), date(2025, 9, 30))),  # across the year
    ],
)
def test_quarter_before_last_quarter_is_a_whole_quarter(
    anchor: date, expected: tuple[date, date]
) -> None:
    assert spans(anchor)["quarter_before_last_quarter"] == expected


def test_same_day_periods_are_named_as_such_and_whole_periods_are_whole() -> None:
    p = spans(date(2026, 11, 30))
    assert set(p) == {
        "previous_month_same_days",
        "previous_quarter_same_days",
        "this_quarter_so_far",
        "month_before_last_month",
        "quarter_before_last_quarter",
        "last_month_a_year_earlier",
        "last_quarter_a_year_earlier",
        "this_week_so_far",
        "last_week",
        "previous_week_same_days",
        "week_before_last_week",
        "last_year",
        "previous_year_same_days",
        "year_before_last_year",
    }
    # The same-day quarter span is not a whole quarter on the demo (Jul 1-Aug 31) ...
    assert p["previous_quarter_same_days"] == (date(2026, 7, 1), date(2026, 8, 31))
    # ... while every "whole" period starts on a month's first day and ends on its last.
    for name in ("month_before_last_month", "quarter_before_last_quarter"):
        start, end = p[name]
        assert start.day == 1 and (end + timedelta(days=1)).day == 1, name
    # Weeks run Monday to Sunday; years are whole calendar years.
    for name in ("last_week", "week_before_last_week"):
        start, end = p[name]
        assert start.weekday() == 0 and (end - start).days == 6, name
    for name in ("last_year", "year_before_last_year"):
        start, end = p[name]
        assert (start.month, start.day, end.month, end.day) == (1, 1, 12, 31), name
