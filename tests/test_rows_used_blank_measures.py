"""Rows used leave out the rows whose value of an ordinary measure is empty, and a group,
period or scope whose rows all lack a value shows an empty value, never 0
(fix/rows-used-blank-measures, owner decision 2026-12-24). A period or category with no rows
at all keeps 0 for sum. One derived_blank warning counts the rows left out, with the app's
caveat "N rows have no <column> and are not included." in English and French."""

from __future__ import annotations

import csv
import io
from datetime import date
from typing import Any

from app.ai.context import explanation_payload
from app.ai.explain import explain_result
from app.analytics.contract import ToolResult
from app.presentation.answer import StructuredAnswer
from app.presentation.format import present
from app.presentation.table_export import shown_table, to_csv
from app.presentation.templates import templated_answer, with_app_caveats
from app.schemas.analysis import PresentedResult
from tests.ai.fakes import FakeApi
from tests.analytics.helpers import call, from_csv

# cost_amount is empty on rows 2, 5, 6 and 7. Rows 7 and 8 have no date (row 7 is also blank).
# Category C and February have rows, none with a cost; March has no rows at all.
CSV = b"""transaction_date,category,sales_amount,cost_amount
2026-01-05,A,20.00,8.00
2026-01-06,A,10.00,
2026-01-07,B,30.00,12.00
2026-01-20,B,15.00,6.00
2026-02-03,C,40.00,
2026-02-04,C,5.00,
,A,7.00,
,B,9.00,3.00
2026-04-02,B,25.00,10.00
"""
ROLES: dict[str, Any] = {"cost_amount": "cost", "sales_amount": "revenue"}
COST = {"column": "cost_amount", "agg": "sum"}
CAVEAT = "4 rows have no cost_amount and are not included."
JANUARY = {"start": "2026-01-01", "end": "2026-01-31"}
FEBRUARY = {"start": "2026-02-01", "end": "2026-02-28"}


def run(
    tool: str, data: bytes = CSV, locale: str = "en-CA", **params: Any
) -> tuple[ToolResult, PresentedResult]:
    result = call(tool, from_csv(data, ROLES), **params)
    return result, present(result, locale, "CAD")  # type: ignore[arg-type]


def warning(result: ToolResult, code: str) -> Any:
    return next((w for w in result.warnings if w.code == code), None)


def csv_rows(shown: PresentedResult) -> list[dict[str, str]]:
    table = shown_table(shown, raw=True)
    assert table is not None
    return list(csv.DictReader(io.StringIO(to_csv(table).decode("utf-8-sig"))))


# ----- rows used and the caveat -----


def test_a_total_counts_only_the_rows_with_a_value() -> None:
    result, shown = run("aggregate_metric", metric=COST)
    assert result.data == {"value": 39.0}  # 8 + 12 + 6 + 3 + 10: unchanged
    assert result.row_count_used == 5
    blank = warning(result, "derived_blank")
    assert (blank.column, blank.count, blank.reasons) == ("cost_amount", 4, None)
    assert explanation_payload(shown)["rows_used"] == "5"
    answer = templated_answer(shown)
    assert CAVEAT in answer.caveats
    assert "Based on 5 rows, 1 of them without a date." in answer.details


def test_mean_median_min_and_max_count_the_same_rows() -> None:
    expected = {"mean": 7.8, "median": 8.0, "min": 3.0, "max": 12.0}
    for agg, value in expected.items():
        result, _ = run("aggregate_metric", metric={"column": "cost_amount", "agg": agg})
        assert (result.data["value"], result.row_count_used) == (value, 5), agg
        assert warning(result, "derived_blank").count == 4, agg


def test_counts_keep_every_row_and_add_no_caveat() -> None:
    for agg in ("count", "count_distinct"):
        result, _ = run("aggregate_metric", metric={"column": "cost_amount", "agg": agg})
        assert result.row_count_used == 9, agg
        assert warning(result, "derived_blank") is None, agg


def test_a_row_both_undated_and_blank_is_counted_once() -> None:
    result, shown = run("aggregate_metric", metric=COST)
    undated = warning(result, "undated_rows")
    assert (undated.count, undated.included) == (1, True)  # 2 undated, 1 of them blank
    assert result.row_count_used + warning(result, "derived_blank").count == 9
    assert templated_answer(shown).caveats[:2] == ["Includes 1 row that has no date.", CAVEAT]


def test_the_caveat_in_english_and_french_singular_and_plural() -> None:
    _, plural = run("aggregate_metric", locale="fr-CA", metric=COST)
    assert "4 lignes sans cost_amount ne sont pas incluses." in templated_answer(plural).caveats
    _, one = run("aggregate_metric", metric=COST, date_range=JANUARY)  # only row 2 is blank
    assert "1 row has no cost_amount and is not included." in templated_answer(one).caveats
    _, une = run("aggregate_metric", locale="fr-CA", metric=COST, date_range=JANUARY)
    assert "1 ligne sans cost_amount n'est pas incluse." in templated_answer(une).caveats


def test_an_ai_caveat_repeating_the_app_caveat_is_dropped() -> None:
    _, shown = run("aggregate_metric", metric=COST)
    ai = StructuredAnswer(
        headline="Total cost_amount is $39.00.",
        details=["Based on 5 rows."],
        caveats=["4 rows without a cost were excluded."],
        explanation_source="ai",
    )
    assert with_app_caveats(ai, shown).caveats.count(CAVEAT) == 1
    assert "4 rows without a cost were excluded." not in with_app_caveats(ai, shown).caveats


# ----- groups, periods and empty values -----


def test_groups_count_rows_with_a_value_and_an_all_blank_group_is_empty() -> None:
    result, shown = run("group_by_dimension", metric=COST, dimension="category", share=True)
    rows = {r["key"]: (r["value"], r["rows"], r["share_pct"]) for r in result.data["rows"]}
    assert rows["A"][:2] == (8.0, 1) and rows["B"][:2] == (31.0, 4)
    assert rows["C"] == (None, 0, None)  # rows, none with a cost: empty, not $0.00
    assert [r["key"] for r in result.data["rows"]] == ["B", "A", "C"]  # empty last
    assert rows["A"][2] + rows["B"][2] == 100.0
    assert sum(r[1] for r in rows.values()) == result.row_count_used == 5
    exported = {r["Category"]: r["Rows"] for r in csv_rows(shown)}
    assert exported == {"B": "4", "A": "1", "C": "0"}
    assert shown.display.table is not None
    table = shown.display.table
    c_row = next(r for r in table.rows if r[0] == "C")
    assert c_row[table.columns.index("value")] == "—"
    assert "—" in shown.display.point_labels[-1]


def test_a_ranking_leaves_out_a_group_without_a_value() -> None:
    result, _ = run("top_bottom_n", metric=COST, dimension="category", n=5, direction="bottom")
    assert [(r["key"], r["value"], r["rows"]) for r in result.data["rows"]] == [
        ("A", 8.0, 1),
        ("B", 31.0, 4),
    ]
    assert result.row_count_used == 5


def test_a_period_with_rows_but_no_value_is_empty_and_one_without_rows_is_zero() -> None:
    result, shown = run("time_series_summary", metric=COST, grain="month")
    rows = [(r["period_start"], r["value"], r["rows"]) for r in result.data["rows"]]
    assert rows == [
        ("2026-01-01", 26.0, 3),
        ("2026-02-01", None, 0),  # two rows, no cost
        ("2026-03-01", 0, 0),  # no rows at all: 0, as before
        ("2026-04-01", 10.0, 1),
    ]
    assert result.row_count_used == 4
    assert warning(result, "derived_blank").count == 3  # rows 2, 5 and 6 (7 has no date)
    summary = result.data["summary"]
    assert (summary["min"], summary["max"]) == (0, 26.0)
    assert [r["Rows"] for r in csv_rows(shown)] == ["3", "0", "0", "1"]
    assert shown.display.point_labels[1].endswith("—")


def test_a_period_with_rows_but_no_value_makes_no_change() -> None:
    result, shown = run("compare_periods", metric=COST, period_a=FEBRUARY, period_b=JANUARY)
    a, b = result.data["period_a"], result.data["period_b"]
    assert (a["value"], a["rows"], b["value"], b["rows"]) == (None, 0, 26.0, 3)
    assert (result.data["change"], result.data["pct_change"]) == (None, None)
    assert result.row_count_used == 3
    assert shown.display.kpi is not None
    assert (shown.display.kpi.value, shown.display.kpi.change) == ("—", "—")


def test_an_empty_base_is_not_a_zero_base() -> None:
    result, _ = run(
        "compare_periods", metric=COST, period_a=JANUARY, period_b=FEBRUARY, dimension="category"
    )
    assert result.data["period_b"]["value"] is None
    rows = {r["key"]: (r["value_a"], r["value_b"], r["change"]) for r in result.data["rows"]}
    # A and B have no rows in February (0, as before); C has rows there but no cost.
    assert rows == {"A": (8.0, 0, 8.0), "B": (18.0, 0, 18.0), "C": (0, None, None)}
    assert warning(result, "zero_base").count == 2  # A and B; never C or the total


def test_a_scope_whose_rows_all_lack_a_value_is_empty_not_zero() -> None:
    only_c = [{"column": "category", "op": "eq", "value": "C"}]
    result, shown = run("aggregate_metric", metric=COST, filters=only_c)
    assert (result.status, result.data, result.row_count_used) == ("ok", {"value": None}, 0)
    assert shown.display.values["value"] == "—"
    answer = templated_answer(shown)
    assert "—" in answer.headline and "$0.00" not in answer.headline
    assert answer.caveats == ["2 rows have no cost_amount and are not included."]
    assert explanation_payload(shown)["rows_used"] == "0"


def test_filters_with_no_rows_still_give_zero() -> None:
    nothing = [{"column": "category", "op": "eq", "value": "Z"}]
    result, _ = run("aggregate_metric", metric=COST, filters=nothing)
    assert (result.status, result.data, result.row_count_used) == ("empty", {"value": 0}, 0)


# ----- outlier_check -----


def test_outliers_count_rows_with_a_value_and_never_check_an_empty_period() -> None:
    result, _ = run("outlier_check", metric=COST, grain="month")
    assert [(v["key"], v["value"]) for v in result.data["values"]] == [
        ("2026-01-01", 26.0),
        ("2026-04-01", 10.0),
    ]  # February has rows but no cost: not a 0 to flag
    assert result.row_count_used == 4
    assert warning(result, "derived_blank").count == 3


def _days(asked: list[str], history: dict[int, list[str]], valued: set[int] | None) -> bytes:
    """Jan 1-30, 2026: one row a day with a cost (only the days in valued when given), extra
    rows by day of month, and the asked day Jan 31 with the given costs ("" is blank)."""
    lines = ["transaction_date,cost_amount"]
    for day in range(1, 31):
        stamp = date(2026, 1, day).isoformat()
        cost = f"{10 + day % 5}.00" if valued is None or day in valued else ""
        lines.append(f"{stamp},{cost}")
        lines += [f"{stamp},{extra}" for extra in history.get(day, [])]
    lines += [f"2026-01-31,{cost}" for cost in asked]
    return ("\n".join(lines) + "\n").encode("utf-8")


ASKED_DAY = {"start": "2026-01-31", "end": "2026-01-31"}


def focus(data: bytes, locale: str = "en-CA") -> tuple[ToolResult, PresentedResult]:
    return run("outlier_check", data, locale, metric=COST, grain="day", date_range=ASKED_DAY)


def test_focus_counts_blank_rows_of_both_sides_once() -> None:
    result, shown = focus(_days(["11.00", ""], {10: [""], 11: [""]}, None))
    data = result.data
    # History Jan 3-30: 28 rows with a cost and 2 blank; the asked day 1 and 1 blank.
    assert (data["focus"]["rows_used"], data["baseline"]["rows_used"]) == (1, 28)
    assert result.row_count_used == data["focus"]["rows_used"] + data["baseline"]["rows_used"]
    assert [w.count for w in result.warnings if w.code == "derived_blank"] == [3]
    assert data["focus"]["unusual"] is False
    assert templated_answer(shown).caveats[0] == "3 rows have no cost_amount and are not included."


def test_focus_with_rows_but_no_value_says_not_available_without_a_call() -> None:
    result, shown = focus(_days(["", ""], {}, None))
    data = result.data
    assert (data["focus"]["unusual"], data["focus"]["reason"]) == (None, "no_values")
    assert (data["focus"]["rows_used"], result.status) == (0, "ok")
    assert warning(result, "derived_blank").count == 2
    answer = templated_answer(shown)
    assert answer.headline.startswith("Total cost_amount is not available for ")
    assert answer.headline.endswith(": its rows have no cost_amount.")
    assert "not unusual" not in answer.headline and "recorded" not in answer.headline
    assert answer.caveats[0] == "2 rows have no cost_amount and are not included."
    _, french = focus(_days(["", ""], {}, None), "fr-CA")
    headline = templated_answer(french).headline
    assert "n'est pas disponible le " in headline and "pas de cost_amount" in headline
    api = FakeApi([])
    explained = explain_result(api.client(), "Was Jan 31 unusual?", shown)
    assert api.requests == [] and explained.calls == [] and explained.failures == []
    assert explained.answer == answer
    assert explained.answer.explanation_source == "template"


def test_focus_with_too_few_earlier_values_keeps_too_little_history() -> None:
    result, shown = focus(_days(["11.00"], {}, {3, 4, 5, 6, 7}))
    data = result.data
    assert (data["focus"]["unusual"], data["focus"]["reason"]) == (None, "too_little_history")
    assert warning(result, "too_few_values").count == data["baseline"]["n"] == 5
    assert (data["focus"]["rows_used"], data["baseline"]["rows_used"]) == (1, 5)
    assert warning(result, "derived_blank").count == 23  # Jan 8-30
    headline = templated_answer(shown).headline
    assert "not enough earlier data" in headline and "only 5" in headline
