"""add_net_sales, add_gross_margin and add_unit_price (PRD 10.8; owner decisions 2026-12-23).

Known answers are computed here with plain pandas (and Decimal for the rounding case), never
through the app (PRD 15.3), and compared with the derived columns and the preview counts.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from functools import cache

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.errors import InvalidParametersError
from app.preparation.enrich import money, registry
from app.preparation.runner import prepare, suggest_steps, validate_steps
from app.schemas.preparation import (
    AddGrossMargin,
    AddNetSales,
    AddUnitPrice,
    AddValueBands,
    FillMissing,
)
from tests.analytics.helpers import DEMO_CSV
from tests.enrich_helpers import CAD, Version, applied, demo_v1, settings_for, uploaded

NET = AddNetSales(
    operation="add_net_sales",
    column="sales_amount",
    discount_column="discount_amount",
    definition="subtract_discount",
)
ALREADY_NET = AddNetSales(
    operation="add_net_sales", column="sales_amount", definition="already_net"
)
MARGIN = AddGrossMargin(
    operation="add_gross_margin", column="sales_amount", cost_column="cost_amount"
)
MARGIN_ON_REVENUE = MARGIN.model_copy(update={"basis": "revenue"})
PRICE = AddUnitPrice(operation="add_unit_price", column="sales_amount", quantity_column="quantity")

# Blanks, a zero quantity, a data error (negative quantity, positive sales), a true return
# (both negative) and a deep discount (negative margin).
EDGE_CSV = b"""transaction_date,product_id,quantity,discount_amount,sales_amount,cost_amount
2026-01-05,P1,2,1.00,20.00,8.00
2026-01-05,P2,1,,10.00,4.00
2026-01-06,P3,0,0.00,0.00,0.00
2026-01-06,P4,-3,0.00,30.00,12.00
2026-01-07,P5,-1,0.00,-15.00,-6.00
2026-01-07,P6,1,9.00,10.00,5.00
2026-01-08,P7,4,2.00,40.00,
2026-01-08,P8,2,0.00,,3.00
"""


@cache
def edge_v1() -> Version:
    return uploaded(EDGE_CSV)


@cache
def demo_money() -> Version:
    return applied(demo_v1(), [NET, MARGIN, PRICE])


def _effect(version: Version, operation: str) -> object:
    assert version.prepared is not None
    return next(e for e in version.prepared.effects if e.operation == operation)


# ----- known answers on the clean demo (plain pandas, outside the app) -----


def test_known_totals_and_the_trap_value() -> None:
    raw = pd.read_csv(DEMO_CSV)
    net = raw["sales_amount"] - raw["discount_amount"]
    margin = net - raw["cost_amount"]
    assert round(raw["sales_amount"].sum(), 2) == 2_999_853.14
    assert round(net.sum(), 2) == 2_850_081.87
    assert round(margin.sum(), 2) == 1_149_009.75
    assert round(margin.sum() / net.sum() * 100, 1) == 40.3
    assert round((margin / net * 100).mean(), 1) == 42.4  # the average of row % (never shown)

    frame = demo_money().frame
    assert round(frame["net_sales"].sum(), 2) == 2_850_081.87
    assert round(frame["gross_profit"].sum(), 2) == 1_149_009.75
    pd.testing.assert_series_equal(
        frame["gross_profit"], margin, check_names=False, check_index=False
    )
    unit = raw["sales_amount"] / raw["quantity"]
    pd.testing.assert_series_equal(
        frame["unit_price_calc"], unit, check_names=False, check_index=False
    )


def test_margin_by_category_known_answers() -> None:
    raw = pd.read_csv(DEMO_CSV)
    raw["net"] = raw["sales_amount"] - raw["discount_amount"]
    raw["margin"] = raw["net"] - raw["cost_amount"]
    sums = raw.groupby("category")[["margin", "net"]].sum()
    expected = {
        "Electronics": (265_466.04, 32.1),
        "Home & Kitchen": (230_790.07, 40.5),
        "Toys & Games": (185_718.61, 42.7),
        "Beauty": (164_969.54, 55.0),
        "Apparel": (139_441.93, 48.5),
        "Sports & Outdoors": (113_099.16, 37.6),
        "Grocery": (24_941.55, 33.0),
        "Books & Stationery": (24_582.85, 44.1),
    }
    for category, (amount, pct) in expected.items():
        row = sums.loc[category]
        assert round(row["margin"], 2) == amount
        assert round(row["margin"] / row["net"] * 100, 1) == pct


def test_electronics_rounds_once_to_32_1() -> None:
    """265,466.04 / 825,714.02 = 32.14988%: rounded once it is 32.1, never 32.15 -> 32.2."""
    exact = Decimal("265466.04") / Decimal("825714.02") * 100
    assert exact.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) == Decimal("32.1")
    assert exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP).quantize(
        Decimal("0.1"), rounding=ROUND_HALF_UP
    ) == Decimal("32.2")  # the double rounding this test guards against


def test_roles_types_and_derivations() -> None:
    version = demo_money()
    derived = {c.column_name: c for c in version.columns if c.is_derived}
    assert {n: (c.inferred_type, c.confirmed_role) for n, c in derived.items()} == {
        "net_sales": ("decimal", "net_revenue"),
        "unit_price_calc": ("decimal", "unit_price"),
        "gross_profit": ("decimal", "profit"),
        "gross_margin_pct": ("decimal", "margin"),
    }
    pct = derived["gross_margin_pct"].derivation or {}
    assert pct["ratio"] == {
        "numerator": "gross_profit",
        "denominator": "net_sales",
        "rule": "margin",
    }
    assert pct["inputs"] == {"base": "net_sales", "cost": "cost_amount"}
    price = derived["unit_price_calc"].derivation or {}
    assert price["ratio"]["rule"] == "unit_price"
    net = derived["net_sales"].derivation or {}
    assert net["roles"] == {"sales_amount": "revenue", "discount_amount": "discount"}


def test_existing_columns_and_rows_never_change() -> None:
    before, after = demo_v1().frame, demo_money().frame
    assert len(after) == len(before)
    pd.testing.assert_frame_equal(after[list(before.columns)], before)


def test_the_preview_states_the_formula_and_the_line_total_assumption() -> None:
    net = _effect(demo_money(), "add_net_sales").money  # type: ignore[attr-defined]
    assert net.formula_display == "net sales = sales_amount − discount_amount"
    assert net.assumption == (
        "discount_amount is read as a line total: the discount for the whole row, not per unit."
    )
    margin = _effect(demo_money(), "add_gross_margin").money  # type: ignore[attr-defined]
    assert margin.formula_display == (
        "gross profit = net_sales − cost_amount; gross margin (%) = gross profit ÷ net_sales × "
        "100 (for a group: total gross profit ÷ total net_sales)"
    )
    assert "line total" in (margin.assumption or "")
    raw = pd.read_csv(DEMO_CSV)
    negative = int(((raw["sales_amount"] - raw["discount_amount"]) < raw["cost_amount"]).sum())
    assert margin.negative_results == negative == 74
    assert "74 rows have a gross profit below zero." in margin.notes


def test_french_wording() -> None:
    run = prepare(demo_v1().frame, [NET], CAD, demo_v1().columns, settings_for(locale="fr-CA"))
    counts = run.effects[0].money
    assert counts is not None
    assert counts.formula_display == "ventes nettes = sales_amount − discount_amount"
    assert counts.assumption is not None and counts.assumption.startswith(
        "discount_amount est lue comme un total de ligne"
    )


# ----- choices -----


def test_net_sales_without_a_definition_is_refused_never_guessed() -> None:
    step = NET.model_copy(update={"definition": None})
    v1 = demo_v1()
    with pytest.raises(InvalidParametersError, match="Choose how net sales is computed"):
        validate_steps([step], v1.columns, v1.frame, settings_for())


def test_already_net_copies_the_revenue() -> None:
    v2 = applied(demo_v1(), [ALREADY_NET])
    pd.testing.assert_series_equal(
        v2.frame["net_sales"], v2.frame["sales_amount"].astype(float), check_names=False
    )
    assert _effect(v2, "add_net_sales").money.assumption is None  # type: ignore[attr-defined]


def test_margin_on_net_sales_needs_net_sales_first() -> None:
    v1 = demo_v1()
    with pytest.raises(registry.EnrichRefusedError, match="Tick net sales"):
        validate_steps([MARGIN], v1.columns, v1.frame, settings_for())
    # Net sales ticked without its definition: the choice is asked for first.
    with pytest.raises(InvalidParametersError, match="Choose how net sales is computed"):
        validate_steps(
            [MARGIN, NET.model_copy(update={"definition": None})],
            v1.columns,
            v1.frame,
            settings_for(),
        )
    validate_steps([MARGIN, NET], v1.columns, v1.frame, settings_for())  # same request: fine
    validate_steps([MARGIN_ON_REVENUE], v1.columns, v1.frame, settings_for())


def test_margin_on_revenue_uses_the_revenue_as_its_base() -> None:
    v2 = applied(demo_v1(), [MARGIN_ON_REVENUE])
    raw = pd.read_csv(DEMO_CSV)
    margin = raw["sales_amount"] - raw["cost_amount"]
    assert round(v2.frame["gross_profit"].sum(), 2) == round(margin.sum(), 2)
    pct = next(c for c in v2.columns if c.column_name == "gross_margin_pct").derivation or {}
    assert pct["ratio"]["denominator"] == "sales_amount"


def test_a_step_needs_its_confirmed_roles() -> None:
    v1 = demo_v1()
    columns = [
        c.model_copy(update={"confirmed_role": "other"}) if c.column_name == "cost_amount" else c
        for c in v1.columns
    ]
    with pytest.raises(registry.EnrichRefusedError, match="Confirm your cost column"):
        validate_steps([MARGIN_ON_REVENUE], columns, v1.frame, settings_for())


# ----- blanks, zeros, negatives and returns -----


def test_blank_inputs_leave_the_result_empty_and_are_counted() -> None:
    v2 = applied(edge_v1(), [NET, MARGIN, PRICE])
    frame = v2.frame
    assert frame["net_sales"].isna().tolist() == [
        False,
        True,
        False,
        False,
        False,
        False,
        False,
        True,
    ]
    assert frame["gross_profit"].isna().tolist() == [
        False, True, False, False, False, False, True, True,
    ]  # fmt: skip
    net = _effect(v2, "add_net_sales").money  # type: ignore[attr-defined]
    assert {i.column: i.rows for i in net.blank} == {"discount_amount": 1, "sales_amount": 1}
    assert "1 row has no discount_amount: net_sales is left empty for it." in net.notes
    assert "If an empty discount_amount means zero, fill it with zero in Clean first." in net.notes
    margin = _effect(v2, "add_gross_margin").money  # type: ignore[attr-defined]
    assert {i.column: i.rows for i in margin.blank} == {"net_sales": 2, "cost_amount": 1}


def test_unit_price_leaves_out_zero_quantities_and_opposite_signs_but_keeps_returns() -> None:
    frame = applied(edge_v1(), [PRICE]).frame
    price = frame["unit_price_calc"].tolist()
    assert price[0] == 10.0
    assert pd.isna(price[2])  # quantity 0
    assert pd.isna(price[3])  # -3 units, +30.00: a data error
    assert price[4] == 15.0  # -1 unit, -15.00: a true return
    counts = _effect(applied(edge_v1(), [PRICE]), "add_unit_price").money  # type: ignore[attr-defined]
    assert (counts.zero_quantity, counts.opposite_signs) == (1, 1)


def test_margin_pct_is_empty_where_the_base_is_not_above_zero() -> None:
    frame = applied(edge_v1(), [MARGIN_ON_REVENUE]).frame
    assert frame["gross_profit"].tolist()[4] == -9.0  # a return lowers the total gross profit
    assert pd.isna(frame["gross_margin_pct"].tolist()[4])
    assert pd.isna(frame["gross_margin_pct"].tolist()[2])  # base 0


@settings(max_examples=40, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.one_of(st.none(), st.integers(-50, 500)),
            st.one_of(st.none(), st.integers(-50, 500)),
        ),
        min_size=1,
        max_size=30,
    )
)
def test_margin_totals_add_up_on_rows_with_both(pairs: list[tuple[int | None, int | None]]) -> None:
    base = pd.Series([p[0] for p in pairs], dtype="Float64")
    cost = pd.Series([p[1] for p in pairs], dtype="Float64")
    margin, pct = money.gross_profit(base, cost)
    both = base.notna() & cost.notna()
    assert margin.notna().tolist() == both.tolist()
    assert margin.sum() == pytest.approx(float(base[both].sum() - cost[both].sum()))
    assert pct[base.astype(float) <= 0].isna().all()


# ----- refresh and staleness -----


def test_a_clean_fill_re_derives_net_sales_and_its_margin() -> None:
    v2 = applied(edge_v1(), [NET, MARGIN_ON_REVENUE])
    fill = FillMissing(operation="fill_missing", column="discount_amount", method="zero")
    v3 = applied(v2, [fill])
    assert v3.frame["net_sales"].isna().sum() == 1  # only the row without sales
    assert v3.prepared is not None and v3.prepared.refreshed is not None
    assert "net_sales" in v3.prepared.refreshed.columns


def test_a_removed_input_removes_the_columns_read_from_it() -> None:
    v2 = applied(demo_v1(), [NET, MARGIN])
    frame = v2.frame.drop(columns=["discount_amount"])
    columns = [c for c in v2.columns if c.column_name != "discount_amount"]
    refreshed = registry.refresh(frame, columns, frozenset(), "en-CA")
    assert refreshed.report is not None
    assert set(refreshed.report.removed) == {"net_sales", "gross_profit", "gross_margin_pct"}
    assert refreshed.report.notes == [
        "net_sales, gross_profit, gross_margin_pct removed: a column they were read from is gone "
        "or no longer holds numbers."
    ]


def test_a_role_change_makes_the_columns_stale_and_suggested_again() -> None:
    v2 = applied(demo_v1(), [NET, MARGIN_ON_REVENUE, PRICE])
    suggested = [s.step.operation for s in _enrich_suggestions(v2)]
    assert "add_net_sales" not in suggested and "add_gross_margin" not in suggested
    changed = [
        c.model_copy(update={"confirmed_role": "other"}) if c.column_name == "cost_amount" else c
        for c in v2.columns
    ]
    stale = registry.stale_columns(changed, settings_for().resolution)
    assert set(stale) == {"gross_profit", "gross_margin_pct"}
    assert (stale["gross_profit"].kind, stale["gross_profit"].source) == ("source", "cost_amount")
    assert registry.stale_columns(v2.columns, settings_for().resolution) == {}
    again = [s.step.operation for s in _enrich_suggestions(Version(v2.profiled, v2.frame, changed))]
    assert "add_gross_margin" in again and "add_net_sales" not in again


def _enrich_suggestions(version: Version) -> list:  # type: ignore[type-arg]
    found = suggest_steps(
        version.frame, version.profiled.profile, version.columns, CAD, settings_for()
    )
    return [s for s in found if s.group == "enrich"]


def test_a_file_column_called_net_sales_is_never_overwritten() -> None:
    data = EDGE_CSV.replace(b"cost_amount\n", b"cost_amount,net_sales\n", 1)
    lines = data.split(b"\n")
    data = b"\n".join([lines[0], *(line + b",1" for line in lines[1:] if line)]) + b"\n"
    v2 = applied(uploaded(data), [NET])
    added = _effect(v2, "add_net_sales").added_columns  # type: ignore[attr-defined]
    assert added[0].name == "net_sales_from_sales_amount" and added[0].renamed
    assert (v2.frame["net_sales"] == 1).all()


# ----- suggestions -----


def test_suggestions_offer_the_choices_and_the_margin_lock() -> None:
    found = {s.step.operation: s for s in _enrich_suggestions(demo_v1())}
    net = found["add_net_sales"]
    assert not net.selected and net.step.definition is None  # type: ignore[union-attr]
    assert [c.step.definition for c in net.choices] == ["subtract_discount", "already_net"]  # type: ignore[union-attr]
    margin = found["add_gross_margin"]
    assert not margin.selected
    assert [(r.operation, r.column) for r in margin.requires] == [("add_net_sales", "sales_amount")]
    assert [c.step.basis for c in margin.choices] == ["revenue"]  # type: ignore[union-attr]
    assert not found["add_unit_price"].selected  # the demo already has unit_price
    assert not found["add_value_bands"].selected


# ----- security review of feat/enrich-money (M1, M2, L1) -----


def test_columns_read_from_a_stale_column_are_stale_too() -> None:
    bands = AddValueBands(operation="add_value_bands", column="gross_profit")
    v2 = applied(demo_v1(), [NET, MARGIN])
    v3 = applied(v2, [bands])
    changed = [
        c.model_copy(update={"confirmed_role": "other"})
        if c.column_name == "discount_amount"
        else c
        for c in v3.columns
    ]
    stale = registry.stale_columns(changed, settings_for().resolution)
    assert set(stale) == {"net_sales", "gross_profit", "gross_margin_pct", "gross_profit_band"}
    assert (stale["net_sales"].source, stale["net_sales"].role) == ("discount_amount", "discount")
    assert (stale["gross_profit"].source, stale["gross_profit"].role) == ("net_sales", None)
    with pytest.raises(registry.EnrichRefusedError, match="Tick net sales"):
        validate_steps([MARGIN], changed, v3.frame, settings_for())


def test_enrich_never_reads_a_derived_column_that_a_clean_of_the_same_request_updates() -> None:
    v2 = applied(edge_v1(), [NET])
    fill = FillMissing(operation="fill_missing", column="discount_amount", method="zero")
    with pytest.raises(InvalidParametersError, match="Apply the Clean steps first"):
        validate_steps([fill, MARGIN], v2.columns, v2.frame, settings_for())
    validate_steps([fill, NET, MARGIN], v2.columns, v2.frame, settings_for())  # rebuilt: fine
    v3 = applied(v2, [fill])  # Clean first, then Enrich
    v4 = applied(v3, [MARGIN])
    frame = v4.frame
    both = frame["net_sales"].notna() & frame["cost_amount"].notna()
    assert (
        frame.loc[both, "gross_profit"]
        == frame.loc[both, "net_sales"] - frame.loc[both, "cost_amount"]
    ).all()


def test_a_column_name_with_the_output_mark_is_never_rewritten() -> None:
    data = EDGE_CSV.replace(b",cost_amount\n", b",@output:gross_profit\n", 1)
    v1 = uploaded(data)
    columns = [
        c.model_copy(update={"confirmed_role": "cost"})
        if c.column_name == "@output:gross_profit"
        else c
        for c in v1.columns
    ]
    step = MARGIN_ON_REVENUE.model_copy(update={"cost_column": "@output:gross_profit"})
    v2 = applied(Version(v1.profiled, v1.frame, columns), [step])
    derivation = next(c for c in v2.columns if c.column_name == "gross_profit").derivation or {}
    assert derivation["inputs"] == {"base": "sales_amount", "cost": "@output:gross_profit"}
    fill = FillMissing(operation="fill_missing", column="discount_amount", method="zero")
    v3 = applied(v2, [fill])
    again = next(c for c in v3.columns if c.column_name == "gross_profit").derivation or {}
    assert again["inputs"]["cost"] == "@output:gross_profit"
    pct = next(c for c in v3.columns if c.column_name == "gross_margin_pct").derivation or {}
    assert pct["ratio"]["numerator"] == "gross_profit"
