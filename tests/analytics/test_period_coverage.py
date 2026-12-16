"""A period wholly outside the data is refused, never answered with a number (TD-057).

The small dataset covers 2024-01-30 to 2024-03-01, with no rows from Feb 2 to Feb 28 (a gap).
Partly covered periods, a gap inside the data, filters that match no rows and true zeros keep
their results.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from app.analytics.contract import ToolContext
from app.analytics.params import PeriodOutsideDataError
from tests.analytics.helpers import call, from_csv, sales, small

FIRST, LAST = date(2024, 1, 30), date(2024, 3, 1)
BEFORE = {"start": "2023-12-01", "end": "2023-12-31"}
JUST_BEFORE = {"start": "2024-01-01", "end": "2024-01-29"}  # ends the day before the data
AFTER = {"start": "2024-12-01", "end": "2024-12-31"}
JUST_AFTER = {"start": "2024-03-02", "end": "2024-03-31"}  # starts the day after the data
PARTLY = {"start": "2024-01-15", "end": "2024-01-31"}  # before, then the first two days
GAP = {"start": "2024-02-02", "end": "2024-02-28"}  # inside the data, no rows

# Twelve rows for correlation_check (it needs at least 10), with the same coverage as SMALL.
_WIDE_DAYS = ["2024-01-30", "2024-01-31", *(f"2024-02-{d:02d}" for d in range(1, 10)), "2024-03-01"]
WIDE = "day,store,sales,units\n" + "".join(
    f"{day},{'AB'[i % 2]},{(i + 1) * 3},{i + 1}\n" for i, day in enumerate(_WIDE_DAYS)
)

# Every tool that takes a period, with arguments that work on its dataset.
PERIOD_TOOLS: list[tuple[str, dict[str, Any], str]] = [
    ("aggregate_metric", {"metric": sales()}, "small"),
    ("group_by_dimension", {"metric": sales(), "dimension": "store"}, "small"),
    ("top_bottom_n", {"metric": sales(), "dimension": "product"}, "small"),
    ("time_series_summary", {"metric": sales(), "grain": "day"}, "small"),
    ("outlier_check", {"metric": sales(), "grain": "day"}, "small"),
    ("outlier_check", {"metric": sales(), "dimension": "store"}, "small"),
    ("correlation_check", {"x": "sales", "y": "units"}, "wide"),
]


def ctx_of(name: str) -> ToolContext:
    return small() if name == "small" else from_csv(WIDE)


@pytest.mark.parametrize(("tool", "arguments", "data"), PERIOD_TOOLS)
@pytest.mark.parametrize("period", [BEFORE, JUST_BEFORE, AFTER, JUST_AFTER])
def test_every_period_tool_refuses_a_period_wholly_outside(
    tool: str, arguments: dict[str, Any], data: str, period: dict[str, str]
) -> None:
    ctx = ctx_of(data)
    with pytest.raises(PeriodOutsideDataError) as refused:
        call(tool, ctx, **arguments, date_range=period)
    error = refused.value
    assert error.periods == (
        (date.fromisoformat(period["start"]), date.fromisoformat(period["end"])),
    )
    assert error.code == "invalid_parameters" and error.status_code == 422


def test_the_error_carries_the_dates_the_data_covers() -> None:
    with pytest.raises(PeriodOutsideDataError) as refused:
        call("aggregate_metric", small(), metric=sales(), date_range=AFTER)
    assert (refused.value.data_start, refused.value.data_end) == (FIRST, LAST)
    # Locale-free: ISO dates only, never a computed value.
    assert refused.value.message == (
        "Invalid parameters: there is no data for 2024-12-01 to 2024-12-31. "
        "The data covers 2024-01-30 to 2024-03-01."
    )


def test_a_preset_after_the_data_with_anchor_today_is_refused() -> None:
    # Old data and anchor="today" (the helpers' clock: 2026-12-07 in Toronto): the last 7
    # days hold no data at all.
    ctx = from_csv("day,sales\n2024-01-30,10\n2024-03-01,40\n", anchor="today")
    with pytest.raises(PeriodOutsideDataError) as refused:
        call("aggregate_metric", ctx, metric=sales(), date_range={"preset": "last_7_days"})
    assert refused.value.periods == ((date(2026, 12, 1), date(2026, 12, 7)),)


# ----- unchanged behaviour -----


def test_a_period_partly_outside_keeps_its_value_and_partial_warning() -> None:
    result = call("aggregate_metric", small(), metric=sales(), date_range=PARTLY)
    assert result.data["value"] == 30  # Jan 30 and Jan 31
    assert result.date_range is not None
    assert (result.date_range.start, result.date_range.end) == (FIRST, date(2024, 1, 31))
    assert [w.code for w in result.warnings] == ["partial_period"]


def test_a_gap_inside_the_data_is_still_an_empty_zero() -> None:
    result = call("aggregate_metric", small(), metric=sales(), date_range=GAP)
    assert (result.status, result.data["value"], result.row_count_used) == ("empty", 0, 0)
    assert [w.code for w in result.warnings] == ["empty_period"]


def test_a_filter_matching_no_rows_is_still_an_empty_zero() -> None:
    result = call(
        "aggregate_metric",
        small(),
        metric=sales(),
        filters=[{"column": "store", "op": "eq", "value": "Nowhere"}],
        date_range={"start": "2024-01-30", "end": "2024-03-01"},
    )
    assert (result.status, result.data["value"]) == ("empty", 0)


def test_a_filter_matching_no_rows_does_not_narrow_the_covered_dates() -> None:
    # Store C has rows only on Mar 1; January is still inside the data, so it is a zero.
    result = call(
        "aggregate_metric",
        small(),
        metric=sales(),
        filters=[{"column": "store", "op": "eq", "value": "C"}],
        date_range={"start": "2024-01-30", "end": "2024-01-31"},
    )
    assert (result.status, result.data["value"]) == ("empty", 0)


def test_a_true_zero_inside_the_covered_dates_is_0() -> None:
    ctx = from_csv("day,sales\n2024-01-01,0\n2024-01-02,0\n2024-01-03,5\n")
    result = call(
        "aggregate_metric",
        ctx,
        metric=sales(),
        date_range={"start": "2024-01-01", "end": "2024-01-02"},
    )
    assert (result.status, result.data["value"]) == ("ok", 0)


def test_no_period_and_the_full_preset_are_never_outside() -> None:
    assert call("aggregate_metric", small(), metric=sales()).data["value"] == 105
    full = call("aggregate_metric", small(), metric=sales(), date_range={"preset": "full"})
    assert full.data["value"] == 105
    assert call("dataset_overview", small()).data["date_coverage"]["end"] == "2024-03-01"


# ----- compare_periods -----


def compare(a: dict[str, str], b: dict[str, str], ctx: ToolContext | None = None) -> Any:
    return call("compare_periods", ctx or small(), metric=sales(), period_a=a, period_b=b)


@pytest.mark.parametrize(("a", "b", "outside"), [(AFTER, PARTLY, AFTER), (PARTLY, BEFORE, BEFORE)])
def test_compare_refuses_when_either_period_is_outside_and_names_it(
    a: dict[str, str], b: dict[str, str], outside: dict[str, str]
) -> None:
    with pytest.raises(PeriodOutsideDataError) as refused:
        compare(a, b)
    assert refused.value.periods == (
        (date.fromisoformat(outside["start"]), date.fromisoformat(outside["end"])),
    )


def test_compare_names_both_periods_when_both_are_outside() -> None:
    with pytest.raises(PeriodOutsideDataError) as refused:
        compare(AFTER, BEFORE)
    assert refused.value.periods == (
        (date(2024, 12, 1), date(2024, 12, 31)),
        (date(2023, 12, 1), date(2023, 12, 31)),
    )


def test_compare_with_a_gap_or_a_partial_period_still_compares() -> None:
    result = compare(PARTLY, GAP)
    assert (result.data["period_a"]["value"], result.data["period_b"]["value"]) == (30, 0)


def test_less_than_a_year_of_data_month_vs_same_month_last_year_names_the_missing_month() -> None:
    # Data from Jan 30 to Mar 1, 2024: "February 2024 against February 2023" has no data for
    # the base month, so no change from 0 is shown; the error names February 2023.
    with pytest.raises(PeriodOutsideDataError) as refused:
        compare(
            {"start": "2024-02-01", "end": "2024-02-29"},
            {"start": "2023-02-01", "end": "2023-02-28"},
        )
    assert refused.value.periods == ((date(2023, 2, 1), date(2023, 2, 28)),)
