"""compare_periods through the registry."""

from __future__ import annotations

import pytest

from app.analytics.params import ParameterError
from tests.analytics.helpers import call, sales, small

FEB = {"start": "2024-02-01", "end": "2024-02-29"}
JAN = {"start": "2024-01-01", "end": "2024-01-31"}


def test_change_and_percentage_change() -> None:
    result = call("compare_periods", small(), metric=sales(), period_a=FEB, period_b=JAN)
    data = result.data
    assert (data["period_a"]["value"], data["period_b"]["value"]) == (35, 30)
    assert data["change"] == 5
    assert data["pct_change"] == pytest.approx(5 * 100 / 30)
    assert (data["period_b"]["start"], data["period_b"]["end"]) == ("2024-01-30", "2024-01-31")
    assert any(w.code == "partial_period" for w in result.warnings)  # January is clipped
    assert result.chart_spec.type == "kpi"
    assert result.row_count_used == 5


def test_swapping_the_periods_negates_the_change() -> None:
    forward = call("compare_periods", small(), metric=sales(), period_a=FEB, period_b=JAN)
    backward = call("compare_periods", small(), metric=sales(), period_a=JAN, period_b=FEB)
    assert backward.data["change"] == -forward.data["change"]
    assert backward.data["pct_change"] == pytest.approx(-5 * 100 / 35)


def test_zero_base_gives_null_percentage_with_a_warning() -> None:
    leap_day = {"start": "2024-02-29", "end": "2024-02-29"}  # only a missing sale
    result = call("compare_periods", small(), metric=sales(), period_a=FEB, period_b=leap_day)
    assert (result.data["change"], result.data["pct_change"]) == (35, None)
    assert [w.count for w in result.warnings if w.code == "zero_base"] == [1]


def test_by_dimension() -> None:
    result = call(
        "compare_periods",
        small(),
        metric=sales(),
        period_a=FEB,
        period_b=JAN,
        dimension="channel",
    )
    rows = [
        (r["key"], r["value_a"], r["value_b"], r["change"], r["pct_change"])
        for r in result.data["rows"]
    ]
    assert rows == [("Online", 35, 10, 25, 250.0), ("In-store", 0, 20, -20, -100.0)]
    assert result.chart_spec.type == "bar"


def test_mean_by_dimension_is_null_where_a_period_has_no_rows() -> None:
    result = call(
        "compare_periods",
        small(),
        metric=sales("mean"),
        period_a=FEB,
        period_b=JAN,
        dimension="channel",
    )
    in_store = next(r for r in result.data["rows"] if r["key"] == "In-store")
    assert (in_store["value_a"], in_store["change"], in_store["pct_change"]) == (None, None, None)


def test_both_periods_are_required() -> None:
    with pytest.raises(ParameterError, match="period_b"):
        call("compare_periods", small(), metric=sales(), period_a=FEB)
