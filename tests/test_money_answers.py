"""Answers about gross profit, gross margin and prices added by Enrich (owner decisions
2026-12-23): a gross margin shows as a percentage rounded once, its change in percentage
points, and the rows an empty input leaves out get one app-written caveat (English and
French), also under "How this was calculated"."""

from __future__ import annotations

from functools import cache

from app.presentation.derived import derivations_of
from app.presentation.format import format_percent, format_points, present
from app.presentation.templates import templated_answer
from app.schemas.preparation import AddGrossMargin, AddNetSales, AddUnitPrice, AddValueBands
from tests.analytics.helpers import call, dataset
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
EDGE = b"""transaction_date,product_id,quantity,discount_amount,sales_amount,cost_amount
2026-01-05,P1,2,1.00,20.00,8.00
2026-01-05,P2,1,,10.00,4.00
2026-01-06,P3,0,0.00,0.00,0.00
2026-01-06,P4,-3,0.00,30.00,12.00
2026-01-07,P5,-1,0.00,-15.00,-6.00
2026-01-08,P7,4,2.00,40.00,
"""


@cache
def demo() -> Version:
    return applied(demo_v1(), [NET, MARGIN])


@cache
def edge() -> Version:
    return applied(uploaded(EDGE), [NET, MARGIN, PRICE])


def _shown(version: Version, tool: str, locale: str = "en-CA", **params: object):  # type: ignore[no-untyped-def]
    result = call(tool, dataset(version.frame, version.columns), **params)
    types = {c.column_name: c.inferred_type for c in version.columns}
    return present(result, locale, "CAD", types, derivations_of(version.columns))  # type: ignore[arg-type]


def test_the_electronics_margin_rounds_once_to_32_1_percent() -> None:
    value = 265_466.04 / 825_714.02 * 100  # 32.14988...
    assert format_percent(value, "en-CA") == "32.1%"
    assert format_percent(value, "fr-CA") == "32,1 %"


def test_margin_pct_by_category_shows_percentages() -> None:
    shown = _shown(demo(), "group_by_dimension", metric=PCT, dimension="category")
    cells = {row[0]: row[1] for row in shown.display.table.rows}
    assert cells["Electronics"] == "32.1%"
    assert cells["Beauty"] == "55.0%"
    notes = shown.display.derived_notes
    assert any("never an average of row percentages" in n for n in notes)


def test_a_change_of_margin_pct_is_in_percentage_points() -> None:
    assert format_points(-1.234, "en-CA", signed=True) == "-1.2 percentage points"
    assert format_points(1.0, "fr-CA", signed=True) == "+1,0 point de pourcentage"
    shown = _shown(
        demo(),
        "compare_periods",
        metric=PCT,
        period_a={"start": "2026-11-01", "end": "2026-11-30"},
        period_b={"start": "2026-10-01", "end": "2026-10-31"},
    )
    assert shown.display.values["change"].endswith("percentage points")
    assert shown.display.values["period_a.value"].endswith("%")


def test_rows_left_out_get_one_caveat_and_a_note() -> None:
    shown = _shown(edge(), "aggregate_metric", metric=PCT)
    expected = (
        "2 rows are not included in gross_margin_pct: 1 has no net_sales, 1 has no cost_amount."
    )
    assert shown.display.derived_notes[-1] == expected
    answer = templated_answer(shown)
    assert answer.caveats[0] == expected
    assert sum(expected in c for c in answer.caveats) == 1


def test_one_reason_reads_as_one_sentence_in_both_languages() -> None:
    metric = {"column": "net_sales", "agg": "sum"}
    english = _shown(edge(), "aggregate_metric", metric=metric)
    assert templated_answer(english).caveats[0] == (
        "1 row has no discount_amount and is not included in net_sales."
    )
    french = _shown(edge(), "aggregate_metric", "fr-CA", metric=metric)
    assert templated_answer(french).caveats[0] == (
        "1 ligne sans discount_amount n'est pas incluse dans net_sales."
    )


def test_unit_price_caveat_names_zero_quantities_and_data_errors() -> None:
    shown = _shown(edge(), "aggregate_metric", metric={"column": "unit_price_calc", "agg": "ratio"})
    assert templated_answer(shown).caveats[0] == (
        "2 rows are not included in unit_price_calc: 1 has a quantity of 0, 1 has quantity and "
        "sales of opposite signs."
    )


def test_a_band_grouping_comes_low_to_high_with_ranks_and_its_limits() -> None:
    bands = AddValueBands(operation="add_value_bands", column="sales_amount")
    version = applied(demo_v1(), [bands])
    shown = _shown(
        version,
        "group_by_dimension",
        metric={"column": "sales_amount", "agg": "sum"},
        dimension="sales_amount_band",
    )
    assert [r["key"] for r in shown.data["rows"]] == ["Low", "Medium", "High"]
    assert [r["rank"] for r in shown.data["rows"]] == [3, 2, 1]  # High sells most
    labels = [row[shown.display.table.columns.index("key")] for row in shown.display.table.rows]
    assert labels == [
        "Low (up to $51.49)",
        "Medium (above $51.49 up to $120.49)",
        "High (above $120.49)",
    ]
    french = _shown(
        version,
        "group_by_dimension",
        "fr-CA",
        metric={"column": "sales_amount", "agg": "sum"},
        dimension="sales_amount_band",
    )
    cells = [row[french.display.table.columns.index("key")] for row in french.display.table.rows]
    assert cells[1] == "Moyen (plus de 51,49\u00a0$ jusqu'à 120,49\u00a0$)"
    assert any("Low up to and including" in n for n in shown.display.derived_notes)


def test_the_stale_source_refusal_in_french() -> None:
    from app.analytics.params import StaleColumn
    from app.presentation.calendar_notes import stale_text

    stale = StaleColumn(
        "gross_margin_pct", ("", None), None, kind="source", source="cost_amount", role="cost"
    )
    reason, alternative = stale_text(stale, "fr-CA")
    assert reason == (
        "gross_margin_pct a été tirée de cost_amount comme colonne de coûts, et les rôles des "
        "colonnes ont changé depuis."
    )
    assert alternative.startswith("Relancez Enrichir dans Préparer les données")


def test_a_caveat_without_reasons_never_lists_nothing() -> None:
    from app.analytics.contract import ToolWarning
    from app.presentation.derived import blank_caveat
    from app.presentation.format import format_count

    warning = ToolWarning(code="derived_blank", column="gross_profit", count=3, reasons={})
    assert blank_caveat(warning, "en-CA", format_count) == (
        "3 rows have no value in gross_profit and are not included."
    )
    assert blank_caveat(warning, "fr-CA", format_count) == (
        "3 lignes sans valeur dans gross_profit ne sont pas incluses."
    )


def test_gross_profit_on_revenue_says_so_in_the_preview_and_the_notes() -> None:
    on_revenue = MARGIN.model_copy(update={"basis": "revenue"})
    version = applied(demo_v1(), [on_revenue])
    assert version.prepared is not None
    money = version.prepared.effects[0].money
    assert money is not None and money.formula_display.startswith(
        "gross profit = sales_amount − cost_amount (on revenue, not net sales); gross margin (%)"
    )
    shown = _shown(version, "aggregate_metric", metric={"column": "gross_profit", "agg": "sum"})
    assert shown.display.derived_notes == [
        "gross_profit: gross profit, sales_amount − cost_amount on each row, on revenue, not net "
        "sales (costs read as line totals)."
    ]
    pct = _shown(version, "aggregate_metric", "fr-CA", metric=PCT)
    assert "sur les revenus et non sur les ventes nettes" in pct.display.derived_notes[0]
    assert pct.display.derived_notes[0].startswith("gross_margin_pct : marge brute (%)")
