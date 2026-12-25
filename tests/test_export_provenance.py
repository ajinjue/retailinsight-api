"""The lines before an exported table and the one-row export of a single-number answer
(app/presentation/table_export.py: provenance_lines, kpi_table; step 6.2).

The notes are what app/questions/export.py passes: display.derived_notes, then the app's own
caveats (templates.app_caveats). Each line appears once, in order (owner addition 3: the
caveats on left-out rows are in the file, without a repeated line).
"""

from __future__ import annotations

import csv
import io

from app.analytics.contract import ToolWarning
from app.presentation.table_export import (
    HeadedTable,
    kpi_table,
    provenance_lines,
    to_csv,
)
from app.presentation.templates import app_caveats
from app.schemas.analysis import PresentedResult
from tests import test_money_answers as money
from tests import test_rows_used_blank as enrich
from tests import test_rows_used_blank_measures as measures
from tests.test_table_export import NOVEMBER, OCTOBER, SALES, presented


def lines(result: PresentedResult, name: str = "Shop sales") -> list[str]:
    notes = [*result.display.derived_notes, *app_caveats(result)]
    return provenance_lines(result, dataset_name=name, version_no=2, notes=notes)


def csv_cells(preface: list[str]) -> list[list[str]]:
    table = HeadedTable(headings=["Value"], rows=[["1"]], keys=["value"])
    text = to_csv(table, preface).decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text, newline="")))


# ----- what the lines say -----


def test_the_lines_name_the_data_the_measure_the_period_and_the_filters() -> None:
    result = presented(
        "group_by_dimension",
        metric=SALES,
        dimension="store_location",
        date_range=NOVEMBER,
        filters=[{"column": "sales_channel", "op": "in", "value": ["Online", "In-store"]}],
    )
    assert lines(result) == [
        "RetailInsight AI export",
        "Dataset: Shop sales (version 2)",
        "Measure: Total of Sales amount",
        "Grouped by: Store location",
        "Period: 2026-11-01 to 2026-11-30",
        "Filters: Sales channel is one of Online, In-store",
        f"Rows used: {result.row_count_used}",
        f"Calculated at: {result.executed_at.isoformat().replace('+00:00', 'Z')}",
    ]


def test_a_comparison_names_both_periods() -> None:
    result = presented("compare_periods", metric=SALES, period_a=NOVEMBER, period_b=OCTOBER)
    assert "Periods: 2026-11-01 to 2026-11-30 compared with 2026-10-01 to 2026-10-31" in lines(
        result
    )


def test_numbers_in_the_lines_are_raw() -> None:
    result = presented(
        "aggregate_metric",
        metric=SALES,
        filters=[{"column": "sales_amount", "op": "between", "value": [1000.5, 2500]}],
    )
    text = lines(result)
    assert "Filters: Sales amount between 1000.5 and 2500" in text
    rows_used = next(line for line in text if line.startswith("Rows used: "))
    assert rows_used.removeprefix("Rows used: ").isdigit()  # no grouping separator


# ----- the app's caveats on left-out rows (owner addition 3) -----


def test_an_empty_measure_caveat_is_in_the_file_once() -> None:
    _, shown = measures.run("aggregate_metric", metric=measures.COST)
    assert measures.CAVEAT in app_caveats(shown)
    assert measures.CAVEAT in shown.display.derived_notes  # both sources hold it
    assert lines(shown).count(measures.CAVEAT) == 1


def test_an_enrich_caveat_is_in_the_file_once_after_its_derivation_note() -> None:
    _, shown = enrich.run("aggregate_metric", metric=enrich.NET_SUM)
    assert enrich.NET_CAVEAT in shown.display.derived_notes
    assert enrich.NET_CAVEAT in app_caveats(shown)
    text = lines(shown)
    assert text.count(enrich.NET_CAVEAT) == 1
    derivation = shown.display.derived_notes[0]
    assert derivation != enrich.NET_CAVEAT and derivation.startswith("net_sales")
    assert text.index(derivation) < text.index(enrich.NET_CAVEAT)


def test_the_undated_caveat_is_in_the_file_and_the_panel_note_is_not() -> None:
    _, shown = enrich.run("aggregate_metric", metric=enrich.NET_SUM)
    text = lines(shown)
    assert "Includes 1 row that has no date." in text
    assert shown.display.undated_note == "Includes 1 row without a date."
    assert shown.display.undated_note not in text


def test_a_caveat_appears_in_the_csv_with_its_own_line() -> None:
    _, shown = measures.run("aggregate_metric", metric=measures.COST)
    rows = csv_cells(lines(shown))
    assert [measures.CAVEAT] in rows
    assert rows[rows.index([]) + 1] == ["Value"]  # an empty line, then the table


def test_a_result_without_caveats_has_no_note_lines() -> None:
    result = presented("aggregate_metric", metric=SALES)
    assert app_caveats(result) == [] and result.display.derived_notes == []
    assert len(lines(result)) == 7


# ----- the 1,000-row limit -----


def test_a_table_cut_at_1000_rows_says_so() -> None:
    result = presented("group_by_dimension", metric=SALES, dimension="store_location")
    cut = result.model_copy(
        update={"warnings": [*result.warnings, ToolWarning(code="truncated", count=1234)]}
    )
    assert lines(cut)[-1] == "Note: the answer has 1234 rows; this file holds the first 1000."
    assert not any(line.startswith("Note:") for line in lines(result))


# ----- formula protection of the lines -----


def test_every_line_is_protected_like_a_cell() -> None:
    preface = ["=1+1", "Dataset: Shop,=HYPERLINK(1) (version 1)", "-cmd", "Rows used: 5"]
    rows = csv_cells(preface)
    assert rows[:4] == [
        ["'=1+1"],
        ["'Dataset: Shop,=HYPERLINK(1) (version 1)"],
        ["'-cmd"],
        ["Rows used: 5"],
    ]


def test_a_filter_value_that_could_be_a_formula_is_protected() -> None:
    result = presented(
        "aggregate_metric",
        metric=SALES,
        filters=[{"column": "store_location", "op": "in", "value": ["Ottawa", "=2+3"]}],
    )
    filters = next(line for line in lines(result) if line.startswith("Filters:"))
    assert csv_cells([filters])[0] == ["'" + filters]


# ----- single-number answers -----


def test_a_single_number_is_one_row_with_its_measure() -> None:
    result = presented("aggregate_metric", "fr-CA", metric=SALES)
    assert kpi_table(result) == HeadedTable(
        headings=["Measure", "Value (CAD)"],
        rows=[["Total of Sales amount", "2999853.14"]],  # raw, whatever the locale
        keys=["", "value"],
    )


def test_a_comparison_is_one_row_with_both_periods_and_the_change() -> None:
    result = presented("compare_periods", metric=SALES, period_a=NOVEMBER, period_b=OCTOBER)
    table = kpi_table(result)
    assert table is not None
    assert table.headings == [
        "Measure",
        "Current period",
        "Current (CAD)",
        "Previous period",
        "Previous (CAD)",
        "Change (CAD)",
        "Change (%)",
    ]
    assert table.rows == [
        [
            "Total of Sales amount",
            "2026-11-01 to 2026-11-30",
            "181212.17",
            "2026-10-01 to 2026-10-31",
            "185445.03",
            "-4232.86",
            "-2.3",
        ]
    ]


def test_a_table_answer_is_not_a_single_number() -> None:
    result = presented("group_by_dimension", metric=SALES, dimension="store_location")
    assert kpi_table(result) is None


def test_an_empty_single_number_has_no_row() -> None:
    result = presented(
        "aggregate_metric",
        metric=SALES,
        filters=[{"column": "store_location", "op": "eq", "value": "Nowhere"}],
    )
    assert result.status == "empty" and kpi_table(result) is None


def test_negative_numbers_in_a_one_row_export_stay_numbers() -> None:
    result = presented("compare_periods", metric=SALES, period_a=NOVEMBER, period_b=OCTOBER)
    table = kpi_table(result)
    assert table is not None
    text = to_csv(table).decode("utf-8-sig")
    [headings, row] = list(csv.reader(io.StringIO(text, newline="")))
    assert row[headings.index("Change (CAD)")] == "-4232.86"  # no leading quote
    assert row[headings.index("Change (%)")] == "-2.3"


# ----- ratio measures added by Enrich: the website's names, never "Ratio of ..." -----


def test_a_gross_margin_ratio_is_named_gross_margin_percent() -> None:
    shown = money._shown(money.demo(), "aggregate_metric", metric=money.PCT)
    assert "Measure: Gross margin %" in lines(shown)
    table = kpi_table(shown)
    assert table is not None and table.rows[0][0] == "Gross margin %"
    assert not any("Ratio of" in line for line in lines(shown))


def test_a_unit_price_ratio_is_named_average_unit_price() -> None:
    metric = {"column": "unit_price_calc", "agg": "ratio"}
    shown = money._shown(money.edge(), "aggregate_metric", metric=metric)
    assert "Measure: Average unit price" in lines(shown)
    table = kpi_table(shown)
    assert table is not None and table.rows[0][0] == "Average unit price"
