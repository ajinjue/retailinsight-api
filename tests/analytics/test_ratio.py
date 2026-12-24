"""The ratio aggregation (owner decisions 2026-12-23): gross margin (%) and average price of a
group or a period are the total of the numerator / the total of the denominator, never the
average of the row values. Known answers come from plain pandas on the clean demo, outside
the app."""

from __future__ import annotations

from functools import cache

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.analytics.params import ParameterError
from app.analytics.ratios import ratio_value
from app.analytics.tools._common import grouped
from app.schemas.preparation import AddGrossMargin, AddNetSales, AddUnitPrice
from tests.analytics.helpers import DEMO_CSV, call, dataset
from tests.enrich_helpers import Version, applied, demo_v1, uploaded

NET = AddNetSales(
    operation="add_net_sales",
    column="sales_amount",
    discount_column="discount_amount",
    definition="subtract_discount",
)
MARGIN = AddGrossMargin(
    operation="add_gross_margin", column="sales_amount", cost_column="cost_amount"
)
PRICE = AddUnitPrice(operation="add_unit_price", column="sales_amount", quantity_column="quantity")
PCT = {"column": "gross_margin_pct", "agg": "ratio"}


@cache
def enriched() -> Version:
    return applied(demo_v1(), [NET, MARGIN, PRICE])


def _ctx(version: Version | None = None) -> object:
    chosen = version or enriched()
    return dataset(chosen.frame, chosen.columns)


def _raw() -> pd.DataFrame:
    raw = pd.read_csv(DEMO_CSV)
    raw["net"] = raw["sales_amount"] - raw["discount_amount"]
    raw["margin"] = raw["net"] - raw["cost_amount"]
    return raw


def test_overall_margin_pct_is_total_margin_over_total_net_sales() -> None:
    raw = _raw()
    expected = raw["margin"].sum() / raw["net"].sum() * 100
    result = call("aggregate_metric", _ctx(), metric=PCT)  # type: ignore[arg-type]
    assert result.data["value"] == pytest.approx(expected)
    assert round(result.data["value"], 1) == 40.3
    assert round((raw["margin"] / raw["net"] * 100).mean(), 1) == 42.4  # never the answer
    assert result.unit == "percent"
    assert not [w for w in result.warnings if w.code == "derived_blank"]


def test_margin_pct_by_category_known_answers() -> None:
    result = call(
        "group_by_dimension",
        _ctx(),  # type: ignore[arg-type]
        metric=PCT,
        dimension="category",
    )
    found = {r["key"]: round(r["value"], 1) for r in result.data["rows"]}
    assert found == {
        "Electronics": 32.1,
        "Home & Kitchen": 40.5,
        "Toys & Games": 42.7,
        "Beauty": 55.0,
        "Apparel": 48.5,
        "Sports & Outdoors": 37.6,
        "Grocery": 33.0,
        "Books & Stationery": 44.1,
    }
    amounts = call(
        "group_by_dimension",
        _ctx(),  # type: ignore[arg-type]
        metric={"column": "gross_profit", "agg": "sum"},
        dimension="category",
    )
    assert {r["key"]: round(r["value"], 2) for r in amounts.data["rows"]}["Electronics"] == (
        265_466.04
    )
    assert amounts.unit == "currency"


def test_average_unit_price_is_total_sales_over_total_quantity() -> None:
    raw = _raw()
    result = call(
        "aggregate_metric",
        _ctx(),  # type: ignore[arg-type]
        metric={"column": "unit_price_calc", "agg": "ratio"},
    )
    assert result.data["value"] == pytest.approx(raw["sales_amount"].sum() / raw["quantity"].sum())
    assert result.unit == "currency"


@pytest.mark.parametrize("agg", ["sum", "mean"])
def test_a_sum_or_an_average_of_row_percentages_is_refused(agg: str) -> None:
    with pytest.raises(ParameterError, match="use agg ratio"):
        call("aggregate_metric", _ctx(), metric={"column": "gross_margin_pct", "agg": agg})  # type: ignore[arg-type]


def test_ratio_on_a_column_that_is_not_a_ratio_is_refused() -> None:
    with pytest.raises(ParameterError, match="is not a ratio"):
        call("aggregate_metric", _ctx(), metric={"column": "sales_amount", "agg": "ratio"})  # type: ignore[arg-type]


def test_share_and_per_day_do_not_apply_to_ratio() -> None:
    with pytest.raises(ParameterError, match="share does not apply"):
        call("group_by_dimension", _ctx(), metric=PCT, dimension="category", share=True)  # type: ignore[arg-type]
    with pytest.raises(ParameterError, match="per_day needs sum or count"):
        call(
            "group_by_dimension",
            _ctx(),  # type: ignore[arg-type]
            metric=PCT,
            dimension="category",
            normalise="per_day",
        )


def test_outlier_check_refuses_ratio() -> None:
    with pytest.raises(ParameterError, match="does not support agg ratio"):
        call("outlier_check", _ctx(), metric=PCT, grain="month")  # type: ignore[arg-type]


def test_time_series_ratio_per_month_has_no_mean() -> None:
    raw = _raw()
    month = pd.to_datetime(raw["transaction_date"]).dt.to_period("M")
    sums = raw.groupby(month)[["margin", "net"]].sum()
    result = call("time_series_summary", _ctx(), metric=PCT, grain="month")  # type: ignore[arg-type]
    rows = {str(r["period_start"])[:7]: r["value"] for r in result.data["rows"]}
    assert rows["2026-11"] == pytest.approx(
        sums.loc[pd.Period("2026-11"), "margin"] / sums.loc[pd.Period("2026-11"), "net"] * 100
    )
    assert result.data["summary"]["mean"] is None
    assert result.data["summary"]["max"] is not None


def test_top_bottom_ranks_groups_by_their_ratio() -> None:
    result = call(
        "top_bottom_n",
        _ctx(),  # type: ignore[arg-type]
        metric=PCT,
        dimension="category",
        n=2,
        direction="top",
    )
    assert [r["key"] for r in result.data["rows"]] == ["Beauty", "Apparel"]


def test_compare_periods_gives_the_change_in_percentage_points() -> None:
    result = call(
        "compare_periods",
        _ctx(),  # type: ignore[arg-type]
        metric=PCT,
        period_a={"start": "2026-11-01", "end": "2026-11-30"},
        period_b={"start": "2026-10-01", "end": "2026-10-31"},
    )
    data = result.data
    assert data["change_unit"] == "points" and data["pct_change"] is None
    assert data["change"] == pytest.approx(data["period_a"]["value"] - data["period_b"]["value"])


# ----- rows left out, said in the answer -----

EDGE = b"""transaction_date,product_id,quantity,discount_amount,sales_amount,cost_amount
2026-01-05,P1,2,1.00,20.00,8.00
2026-01-05,P2,1,,10.00,4.00
2026-01-06,P3,0,0.00,0.00,0.00
2026-01-06,P4,-3,0.00,30.00,12.00
2026-01-07,P5,-1,0.00,-15.00,-6.00
2026-01-08,P7,4,2.00,40.00,
"""


@cache
def edge() -> Version:
    return applied(uploaded(EDGE), [NET, MARGIN, PRICE])


def test_rows_left_out_of_a_margin_are_counted_with_their_reasons() -> None:
    result = call("aggregate_metric", _ctx(edge()), metric=PCT)  # type: ignore[arg-type]
    blank = next(w for w in result.warnings if w.code == "derived_blank")
    assert blank.count == 2 and blank.reasons == {"net_sales": 1, "cost_amount": 1}
    frame = edge().frame
    kept = frame["gross_profit"].notna()
    assert result.data["value"] == pytest.approx(
        frame.loc[kept, "gross_profit"].sum() / frame.loc[kept, "net_sales"].sum() * 100
    )


def test_average_unit_price_leaves_out_zero_quantities_and_data_errors_but_keeps_returns() -> None:
    result = call(
        "aggregate_metric",
        _ctx(edge()),  # type: ignore[arg-type]
        metric={"column": "unit_price_calc", "agg": "ratio"},
    )
    # Kept: 20/2, 10/1, -15/-1, 40/4; left out: quantity 0 and -3 units for +30.00.
    assert result.data["value"] == pytest.approx((20 + 10 - 15 + 40) / (2 + 1 - 1 + 4))
    blank = next(w for w in result.warnings if w.code == "derived_blank")
    assert blank.count == 2 and blank.reasons == {"zero_quantity": 1, "opposite_signs": 1}


def test_a_sum_of_net_sales_counts_its_empty_rows() -> None:
    result = call(
        "aggregate_metric",
        _ctx(edge()),  # type: ignore[arg-type]
        metric={"column": "net_sales", "agg": "sum"},
    )
    blank = next(w for w in result.warnings if w.code == "derived_blank")
    assert blank.count == 1 and blank.reasons == {"discount_amount": 1}


# ----- invariants -----


@settings(max_examples=40, deadline=None)
@given(
    st.lists(
        st.tuples(st.sampled_from("abc"), st.floats(-100, 1000), st.floats(1, 1000)),
        min_size=1,
        max_size=30,
    )
)
def test_a_group_ratio_is_its_totals_divided(rows: list[tuple[str, float, float]]) -> None:
    frame = pd.DataFrame(rows, columns=["key", "num", "den"])
    sides = frame[["num", "den"]].copy()
    sides.attrs["rule"] = "unit_price"
    table = grouped(frame, sides, frame["key"], "ratio")
    for _, row in table.iterrows():
        part = frame[frame["key"] == row["key"]]
        expected = ratio_value(part["num"].sum(), part["den"].sum(), "unit_price")
        assert row["value"] == pytest.approx(expected)
        assert row["rows"] == len(part)
