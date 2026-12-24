"""Rows used leave out the rows a derived_blank warning names (fix/rows-used-blank-derived,
owner decision 2026-12-24): the explanation payload, the templated answer, the "Rows used"
panel and the Rows column of tables (and their CSV export) count only the rows behind the
value; each row once. A row both undated and blank is in neither count. Values, totals and
caveats stay as they were, except that a group or scope whose rows are all blank has an empty
value, also for sum (fix/rows-used-blank-measures)."""

from __future__ import annotations

import csv
import io
from functools import cache
from typing import Any

from app.ai.context import explanation_payload
from app.analytics.contract import ToolResult
from app.presentation.derived import derivations_of
from app.presentation.format import present
from app.presentation.table_export import shown_table, to_csv
from app.presentation.templates import templated_answer
from app.schemas.analysis import PresentedResult
from app.schemas.preparation import AddGrossMargin, AddNetSales
from tests.analytics.helpers import call, dataset
from tests.enrich_helpers import Version, applied, uploaded

# net_sales is empty where discount_amount is (rows 2, 4, 6, 7); gross_margin_pct also where
# cost_amount is (rows 5, 7). Row 7 has no date and no net_sales; row 8 has no date only.
# Category C has one row, and it is blank.
CSV = b"""transaction_date,category,quantity,discount_amount,sales_amount,cost_amount
2026-01-05,A,2,1.00,20.00,8.00
2026-01-05,A,1,,10.00,4.00
2026-01-06,B,1,0.00,30.00,12.00
2026-01-20,B,1,,15.00,6.00
2026-02-03,A,1,2.00,40.00,
2026-02-04,C,1,,5.00,2.00
,A,1,,7.00,
,B,1,0.00,9.00,3.00
2026-02-10,B,2,1.00,25.00,10.00
"""
NET = AddNetSales(
    operation="add_net_sales",
    column="sales_amount",
    discount_column="discount_amount",
    definition="subtract_discount",
)
MARGIN = AddGrossMargin(
    operation="add_gross_margin", column="sales_amount", cost_column="cost_amount"
)
NET_SUM = {"column": "net_sales", "agg": "sum"}
MARGIN_PCT = {"column": "gross_margin_pct", "agg": "ratio"}
NET_CAVEAT = "4 rows have no discount_amount and are not included in net_sales."


@cache
def version() -> Version:
    return applied(uploaded(CSV), [NET, MARGIN])


def run(tool: str, **params: Any) -> tuple[ToolResult, PresentedResult]:
    v = version()
    result = call(tool, dataset(v.frame, v.columns), **params)
    types = {c.column_name: c.inferred_type for c in v.columns}
    return result, present(result, "en-CA", "CAD", types, derivations_of(v.columns))  # type: ignore[arg-type]


def warning(result: ToolResult, code: str) -> Any:
    return next(w for w in result.warnings if w.code == code)


def csv_rows(shown: PresentedResult) -> list[dict[str, str]]:
    table = shown_table(shown, raw=True)
    assert table is not None
    text = to_csv(table).decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def test_a_total_counts_only_the_rows_behind_it() -> None:
    result, shown = run("aggregate_metric", metric=NET_SUM)
    assert result.data == {"value": 120.0}  # 19 + 30 + 38 + 9 + 24: unchanged
    assert result.row_count_used == 5  # 9 rows in scope, 4 blank
    assert warning(result, "derived_blank").count == 4
    assert explanation_payload(shown)["rows_used"] == "5"
    answer = templated_answer(shown)
    assert "Based on 5 rows, 1 of them without a date." in answer.details
    assert NET_CAVEAT in answer.caveats


def test_a_row_both_undated_and_blank_is_counted_once() -> None:
    result, shown = run("aggregate_metric", metric=NET_SUM)
    undated = warning(result, "undated_rows")
    assert (undated.count, undated.included) == (1, True)  # 2 without a date, 1 of them blank
    assert shown.display.undated_note == "Includes 1 row without a date."
    assert templated_answer(shown).caveats[0] == "Includes 1 row that has no date."
    plain, _ = run("aggregate_metric", metric={"column": "sales_amount", "agg": "sum"})
    assert (warning(plain, "undated_rows").count, plain.row_count_used) == (2, 9)


def test_a_period_leaves_undated_rows_out_and_keeps_their_count() -> None:
    january = {"start": "2026-01-01", "end": "2026-01-31"}
    result, shown = run("aggregate_metric", metric=NET_SUM, date_range=january)
    assert (result.data, result.row_count_used) == ({"value": 49.0}, 2)
    undated = warning(result, "undated_rows")
    assert (undated.count, undated.included) == (2, False)
    assert "Based on 2 rows (2 rows without a date left out)." in templated_answer(shown).details


def test_a_grouped_result_rows_add_up_to_rows_used() -> None:
    result, shown = run("group_by_dimension", metric=NET_SUM, dimension="category")
    rows = {r["key"]: (r["value"], r["rows"]) for r in result.data["rows"]}
    assert rows == {"B": (63.0, 3), "A": (57.0, 2), "C": (None, 0)}  # C kept: no value, 0 rows
    assert [r["key"] for r in result.data["rows"]] == ["B", "A", "C"]
    assert sum(r for _, r in rows.values()) == result.row_count_used == 5
    exported = {r["Category"]: r["Rows"] for r in csv_rows(shown)}
    assert exported == {"B": "3", "A": "2", "C": "0"}


def test_top_bottom_rows_leave_out_blank_rows() -> None:
    result, _ = run("top_bottom_n", metric=NET_SUM, dimension="category", n=5, direction="top")
    # C has no value (its only row is blank), so it is not ranked.
    assert [(r["key"], r["rows"]) for r in result.data["rows"]] == [("B", 3), ("A", 2)]
    assert result.row_count_used == 5


def test_a_time_series_rows_add_up_to_rows_used() -> None:
    result, shown = run("time_series_summary", metric=NET_SUM, grain="month")
    assert [(r["value"], r["rows"]) for r in result.data["rows"]] == [(49.0, 2), (62.0, 2)]
    assert sum(r["rows"] for r in result.data["rows"]) == result.row_count_used == 4
    assert [r["Rows"] for r in csv_rows(shown)] == ["2", "2"]


def test_a_ratio_counts_a_row_missing_both_inputs_once() -> None:
    result, shown = run("aggregate_metric", metric=MARGIN_PCT)
    blank = warning(result, "derived_blank")
    assert (blank.count, blank.reasons) == (5, {"net_sales": 4, "cost_amount": 2})
    assert result.row_count_used == 4  # 9 - 5: row 7 lacks both inputs, counted once
    assert explanation_payload(shown)["rows_used"] == "4"
    grouped, _ = run("group_by_dimension", metric=MARGIN_PCT, dimension="category")
    rows = {r["key"]: (r["value"], r["rows"]) for r in grouped.data["rows"]}
    assert rows["C"] == (None, 0)
    assert sum(r for _, r in rows.values()) == grouped.row_count_used == 4


def test_overlapping_periods_subtract_a_shared_blank_row_once() -> None:
    result, _ = run(
        "compare_periods",
        metric=NET_SUM,
        period_a={"start": "2026-01-01", "end": "2026-02-05"},
        period_b={"start": "2026-01-06", "end": "2026-02-28"},
    )
    # In scope: rows 1-6 and 9 (7); blank: 2, 4 (in both periods) and 6.
    assert warning(result, "derived_blank").count == 3
    assert result.row_count_used == 4
    assert (result.data["period_a"]["rows"], result.data["period_b"]["rows"]) == (3, 3)
    assert (result.data["period_a"]["value"], result.data["period_b"]["value"]) == (87.0, 92.0)


def test_a_scope_whose_rows_are_all_blank_keeps_its_answer() -> None:
    only_c = [{"column": "category", "op": "eq", "value": "C"}]
    result, shown = run("aggregate_metric", metric=NET_SUM, filters=only_c)
    # Rows, but none with a value: an empty value, never a made-up 0.
    assert (result.status, result.data, result.row_count_used) == ("ok", {"value": None}, 0)
    assert shown.display.values["value"] == "—"
    assert templated_answer(shown).caveats == [
        "1 row has no discount_amount and is not included in net_sales."
    ]
