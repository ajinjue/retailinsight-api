"""compare_periods through the registry."""

from __future__ import annotations

import pytest

from app.analytics.contract import MAX_RESULT_ROWS
from app.analytics.params import ParameterError
from app.presentation.format import present
from tests.analytics.helpers import call, from_csv, sales, small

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
    assert result.row_count_used == 4  # 5 rows; Feb 29 has no sale


def test_swapping_the_periods_negates_the_change() -> None:
    forward = call("compare_periods", small(), metric=sales(), period_a=FEB, period_b=JAN)
    backward = call("compare_periods", small(), metric=sales(), period_a=JAN, period_b=FEB)
    assert backward.data["change"] == -forward.data["change"]
    assert backward.data["pct_change"] == pytest.approx(-5 * 100 / 35)


def test_zero_base_gives_null_percentage_with_a_warning() -> None:
    no_rows = {"start": "2024-02-02", "end": "2024-02-28"}  # inside the data, no rows: 0
    result = call("compare_periods", small(), metric=sales(), period_a=FEB, period_b=no_rows)
    assert (result.data["period_b"]["value"], result.data["period_b"]["rows"]) == (0, 0)
    assert (result.data["change"], result.data["pct_change"]) == (35, None)
    assert [w.count for w in result.warnings if w.code == "zero_base"] == [1]


def test_a_base_with_rows_but_no_value_is_empty_not_a_zero_base() -> None:
    leap_day = {"start": "2024-02-29", "end": "2024-02-29"}  # only a missing sale
    result = call("compare_periods", small(), metric=sales(), period_a=FEB, period_b=leap_day)
    assert (result.data["period_b"]["value"], result.data["period_b"]["rows"]) == (None, 0)
    assert (result.data["change"], result.data["pct_change"]) == (None, None)
    assert not [w for w in result.warnings if w.code == "zero_base"]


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


def test_overlapping_periods_count_each_row_once() -> None:
    feb_to_march = {"start": "2024-02-01", "end": "2024-03-01"}
    result = call("compare_periods", small(), metric=sales(), period_a=FEB, period_b=feb_to_march)
    # Feb 29 has no sale, so it is not used on either side.
    assert (result.data["period_a"]["rows"], result.data["period_b"]["rows"]) == (2, 3)
    assert result.row_count_used == 3  # the two February rows with a sale are in both periods


def test_by_dimension_is_capped_like_group_by_dimension() -> None:
    """PRD 10.4: at most MAX_RESULT_ROWS categories, sorted by change, with a truncated warning."""
    groups = MAX_RESULT_ROWS + 5
    lines = ["day,customer,sales"]
    for i in range(groups):
        lines += [f"2024-02-01,c{i:04d},{i + 1}", f"2024-01-01,c{i:04d},1"]
    ctx = from_csv("\n".join(lines) + "\n")
    result = call(
        "compare_periods",
        ctx,
        metric={"column": "sales", "agg": "sum"},
        period_a={"start": "2024-02-01", "end": "2024-02-29"},
        period_b={"start": "2024-01-01", "end": "2024-01-31"},
        dimension="customer",
    )
    rows = result.data["rows"]
    assert len(rows) == MAX_RESULT_ROWS
    changes = [r["change"] for r in rows]
    assert changes == sorted(changes, reverse=True)
    assert rows[0] == {
        "key": f"c{groups - 1:04d}",
        "value_a": groups,
        "value_b": 1,
        "change": groups - 1,
        "pct_change": (groups - 1) * 100.0,
    }
    [truncated] = [w for w in result.warnings if w.code == "truncated"]
    assert truncated.count == groups
    grouped = call(
        "group_by_dimension", ctx, dimension="customer", metric={"column": "sales", "agg": "sum"}
    )
    assert [w.model_dump() for w in grouped.warnings if w.code == "truncated"] == [
        truncated.model_dump()
    ]
    assert result.chart_spec.type == grouped.chart_spec.type == "table"  # too many to chart
    display = present(result, "en-CA", "CAD").display
    assert display.table is not None and len(display.table.rows) == MAX_RESULT_ROWS
