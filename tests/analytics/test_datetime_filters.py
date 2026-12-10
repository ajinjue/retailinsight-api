"""A date-only filter value on a datetime column means that whole calendar day (business time)."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from app.analytics.params import ParameterError
from tests.analytics.helpers import call, dataset, manual

# Local business times. Amounts are powers of two, so each total names the rows it includes.
FRAME = pd.DataFrame(
    {
        "sold_at": pd.to_datetime(
            ["2026-03-30 09:00", "2026-03-31 00:00", "2026-03-31 15:00", "2026-04-01 00:00"]
        ),
        "amount": [4.0, 1.0, 2.0, 8.0],
    }
)


def _total(op: str, value: Any, time_zone: str | None = None) -> Any:
    ctx = manual(FRAME, {"sold_at": "datetime", "amount": "decimal"})
    if time_zone is not None:
        ctx = dataset(ctx.frame, ctx.data.columns, time_zone=time_zone)
    result = call(
        "aggregate_metric",
        ctx,
        metric={"column": "amount", "agg": "sum"},
        filters=[{"column": "sold_at", "op": op, "value": value}],
    )
    return result.data["value"]


@pytest.mark.parametrize(
    ("op", "value", "total"),
    [
        ("between", ["2026-03-30", "2026-03-31"], 7),  # up to the end of the 31st
        ("lte", "2026-03-31", 7),
        ("eq", "2026-03-31", 3),  # that calendar day, not only midnight
        ("neq", "2026-03-31", 12),
        ("gt", "2026-03-31", 8),  # none of the 31st
        ("gte", "2026-03-31", 11),
        ("lt", "2026-03-31", 4),
        ("in", ["2026-03-30", "2026-04-01"], 12),
        ("not_in", ["2026-03-31"], 12),
        ("between", ["2026-03-31", "2026-03-31"], 3),
    ],
)
def test_date_only_values_cover_the_whole_day(op: str, value: Any, total: float) -> None:
    assert _total(op, value) == total


def test_date_times_still_compare_exactly_and_mix_with_dates() -> None:
    assert _total("lte", "2026-03-31 00:00:00") == 5
    assert _total("eq", "2026-03-31 15:00:00") == 2
    assert _total("between", ["2026-03-31", "2026-03-31 12:00:00"]) == 1


def test_an_aware_date_time_is_read_in_the_business_time_zone() -> None:
    # 19:00 UTC is 15:00 in Toronto (EDT) on 31 March 2026.
    assert _total("eq", "2026-03-31T19:00:00+00:00", time_zone="America/Toronto") == 2


def test_between_still_needs_low_before_high() -> None:
    with pytest.raises(ParameterError, match="low <= high"):
        _total("between", ["2026-03-31 12:00:00", "2026-03-30"])


@pytest.mark.parametrize("value", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"])
def test_aware_values_beyond_the_date_range_are_a_422_not_a_500(value: str) -> None:
    """Security review M1: moving these into the business zone leaves Python's date range."""
    with pytest.raises(ParameterError) as refused:
        _total("eq", value)
    assert refused.value.status_code == 422
    assert "'sold_at' needs dates" in refused.value.message


@pytest.mark.parametrize(
    ("op", "value"),
    [
        ("eq", "0001-01-01"),
        ("lte", "2262-04-11"),
        ("eq", "9999-12-31"),  # its end, the next midnight, is still representable
        ("between", ["0001-01-01", "9999-12-31 23:59:59"]),
    ],
)
def test_far_dates_filter_normally(op: str, value: Any) -> None:
    expected = 15 if op in ("lte", "between") else 0
    assert _total(op, value) == expected
