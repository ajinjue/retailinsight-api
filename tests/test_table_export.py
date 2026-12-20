"""The exported table and its cells (app/presentation/table_export.py).

shown_table() ports the website's table rules (retailinsight-web src/lib/analyst-result.ts and
analyst-outlier.ts); shown_table(raw=True) is the CSV: the same rows, columns and headings with
raw values and each numeric column's unit. tests/fixtures/table_export_cases.json pins both for
real results of the demo data; its "expected" tables go into the website's own test (Lovable
prompt), so a change on either side shows up (until the API sends the headings, TD-075).
Regenerate the file only for an intended change:
UPDATE_TABLE_EXPORT_CASES=1 uv run pytest tests/test_table_export.py.
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from app.presentation.format import present, raw_number
from app.presentation.table_export import (
    HeadedTable,
    protect_cell,
    readable_key,
    shown_table,
    to_csv,
)
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo

CASES = Path(__file__).parent / "fixtures" / "table_export_cases.json"
SALES = {"column": "sales_amount", "agg": "sum"}
NOVEMBER = {"start": "2026-11-01", "end": "2026-11-30"}
OCTOBER = {"start": "2026-10-01", "end": "2026-10-31"}


def presented(name: str, locale: str = "en-CA", **arguments: Any) -> PresentedResult:
    ctx = demo()
    types = {c.column_name: c.inferred_type for c in ctx.data.columns}
    return present(call(name, ctx, **arguments), locale, "CAD", types)  # type: ignore[arg-type]


# ----- formula protection (owner cases first) -----


@pytest.mark.parametrize(
    ("cell", "kept"),
    [
        ("-2+3", False),
        ("-SUM(A1)", False),
        ("\u22124\u00a0232,86\u00a0$", True),  # Unicode minus: not a formula start
        ("-$4,232.86", False),  # a display string: the export writes -4232.86 instead
        ("-4232.86", True),  # a plain raw number
        ("-2.3", True),
        ("-3", True),
        ("17.4", True),
        ("+5", False),  # raw numbers never carry a plus sign
        ("-4232.861.5", False),
        ("-1e5", False),
        ("- 5", False),
        ("-5 apples", False),
        ("=HYPERLINK(\u0022x\u0022)", False),
        ("+1+1", False),
        ("@SUM(A1)", False),
        ("\u0009x", False),
        ("\u000dx", False),
        ("=1", False),
        ("Montr\u00e9al", True),
        ("Caf\u00e9 \u2013 Toronto", True),
        ("", True),
    ],
)
def test_formula_protection(cell: str, kept: bool) -> None:
    assert protect_cell(cell) == (cell if kept else "'" + cell)


@pytest.mark.parametrize(
    "cell",
    [
        "Shoes;=cmd|' /C calc'!A0",  # a ";" spreadsheet would start a cell at "="
        "x\u0009=1+1",
        "x; +1",
        "Ottawa,@SUM(A1)",
    ],
)
def test_a_formula_after_a_separator_inside_a_cell_is_protected(cell: str) -> None:
    # security review M1: Excel with ";" as its list separator (fr-CA) splits there.
    assert protect_cell(cell) == "'" + cell


@pytest.mark.parametrize("cell", [" =1", "\u00a0=1", "\uff1d1", "Caf\u00e9; Toronto"])
def test_text_that_cannot_start_a_formula_stays_as_it_is(cell: str) -> None:
    # A leading space, no-break space or full-width equals sign is not read as a formula.
    assert protect_cell(cell) == cell


def test_the_file_is_utf8_with_a_bom_crlf_and_every_cell_quoted() -> None:
    table = HeadedTable(
        ["=Region", "Value (CAD)"], [["Montr\u00e9al", "-4232.86"], ["Shoes;=1+1", "x"]], ["", ""]
    )
    content = to_csv(table)
    assert content.startswith(b"\xef\xbb\xbf")
    text = content[3:].decode("utf-8")
    assert text == (
        "\u0022'=Region\u0022,\u0022Value (CAD)\u0022\u000d\u000a"
        "\u0022Montr\u00e9al\u0022,\u0022-4232.86\u0022\u000d\u000a"
        "\u0022'Shoes;=1+1\u0022,\u0022x\u0022\u000d\u000a"
    )
    assert list(csv.reader(io.StringIO(text, newline=""))) == [
        ["'=Region", "Value (CAD)"],
        ["Montr\u00e9al", "-4232.86"],
        ["'Shoes;=1+1", "x"],
    ]


# ----- raw numbers (app/presentation/format.py) -----


@pytest.mark.parametrize(
    ("value", "kind", "text"),
    [
        (870018.7600000001, "currency", "870018.76"),
        (-4232.855, "currency", "-4232.86"),
        (5, "currency", "5.00"),
        (-2.345, "percent", "-2.3"),
        (29.04, "percent", "29.0"),
        (1856, "count", "1856"),
        (2.5, "count", "2.5"),  # as format_count shows it
        (0.4567, "ratio", "0.46"),
        (3.10, "number", "3.1"),
        (-0.001, "number", "0"),
        (1234567.0, "number", "1234567"),
    ],
)
def test_raw_numbers_are_plain(value: float, kind: str, text: str) -> None:
    assert raw_number(value, kind) == text


# ----- the shown table and its raw form -----


def test_readable_keys_follow_the_website() -> None:
    assert readable_key("product_name") == "Product name"
    assert readable_key("salesAmount") == "Sales amount"
    assert readable_key("__") == "__"


def test_a_grouped_table_names_its_first_column_after_the_grouping() -> None:
    result = presented(
        "group_by_dimension", "fr-CA", metric=SALES, dimension="category", share=True
    )
    table = shown_table(result)
    raw = shown_table(result, raw=True)
    assert table is not None and raw is not None and result.display.table is not None
    assert table.headings == ["Category", "Value", "Rows", "Share"]
    assert table.rows == result.display.table.rows  # the display strings
    assert raw.headings == ["Category", "Value (CAD)", "Rows", "Share (%)"]
    assert raw.rows[0] == ["Electronics", "870018.76", "1856", "29.0"]
    assert len(raw.rows) == len(table.rows)


def test_a_comparison_names_its_units() -> None:
    result = presented(
        "compare_periods",
        "fr-CA",
        metric=SALES,
        dimension="category",
        period_a=NOVEMBER,
        period_b=OCTOBER,
    )
    raw = shown_table(result, raw=True)
    assert raw is not None
    assert raw.headings == [
        "Category",
        "Current (CAD)",
        "Previous (CAD)",
        "Change (CAD)",
        "Change (%)",
    ]
    assert raw.rows[0] == ["Electronics", "58258.33", "49639.59", "8618.74", "17.4"]


def test_periods_are_iso_dates() -> None:
    weekly = shown_table(presented("time_series_summary", metric=SALES, grain="week"), raw=True)
    assert weekly is not None
    assert weekly.headings == ["Week", "Value (CAD)", "Rows"]
    assert weekly.rows[0][0] == "2025-05-26"  # a week by its start date (a Monday)


def test_an_outlier_table_has_no_asked_column_and_says_high_or_low() -> None:
    result = presented("outlier_check", metric=SALES, grain="day")
    table = shown_table(result)
    assert table is not None
    # A sum keeps "Value" (the website names only other aggregations); direction -> Unusual?
    assert table.headings == ["Day", "Value", "Rows", "Unusual?"]
    assert table.rows and {r[3] for r in table.rows} <= {"High", "Low"}
    raw = shown_table(result, raw=True)
    assert raw is not None
    assert raw.headings == ["Day", "Value (CAD)", "Rows", "Unusual?"]
    assert raw.rows[0] == ["2025-06-14", "11041.12", "47", "High"]


def test_a_focus_answer_is_one_table_with_asked_and_earlier_rows() -> None:
    result = presented(
        "outlier_check",
        metric=SALES,
        grain="day",
        date_range={"start": "2026-11-30", "end": "2026-11-30"},
    )
    table = shown_table(result)
    assert table is not None
    assert table.headings == ["Day", "Sales amount", "Unusual?", "Period"]
    assert table.rows[0][0] == "Nov 30, 2026" and table.rows[0][2:] == ["No", "Asked"]
    assert ["Nov 27, 2026", "$13,431.17", "High", "Earlier"] in table.rows
    raw = shown_table(result, raw=True)
    assert raw is not None
    assert raw.headings == ["Day", "Sales amount (CAD)", "Unusual?", "Period"]
    assert raw.rows[0] == ["2026-11-30", "4110.06", "No", "Asked"]
    assert ["2026-11-27", "13431.17", "High", "Earlier"] in raw.rows


def test_an_empty_result_has_no_table() -> None:
    result = presented(
        "group_by_dimension",
        metric=SALES,
        dimension="store_location",
        filters=[{"column": "store_location", "op": "eq", "value": "Nowhere"}],
    )
    assert result.status == "empty" and shown_table(result) is None
    assert shown_table(result, raw=True) is None


# ----- the cases shared with the website -----


def _cases() -> list[dict[str, Any]]:
    inputs = [
        ("grouped", "group_by_dimension", "en-CA", {"metric": SALES, "dimension": "category"}),
        ("time series fr-CA", "time_series_summary", "fr-CA", {"metric": SALES, "grain": "month"}),
        ("unusual months", "outlier_check", "en-CA", {"metric": SALES, "grain": "month"}),
        (
            "unusual day asked",
            "outlier_check",
            "fr-CA",
            {
                "metric": SALES,
                "grain": "day",
                "date_range": {"start": "2026-11-30", "end": "2026-11-30"},
            },
        ),
    ]
    cases = []
    for name, tool, locale, arguments in inputs:
        result = presented(tool, locale, **arguments)
        table = shown_table(result)
        raw = shown_table(result, raw=True)
        assert table is not None and raw is not None, name
        cases.append(
            {
                "name": name,
                "result": result.model_dump(mode="json"),
                # The website's table (display strings), for the website's own test.
                "expected": {"headings": table.headings, "rows": table.rows},
                # The CSV (raw values, units in the headings): the API side only.
                "csv": {"headings": raw.headings, "rows": raw.rows},
            }
        )
    return cases


def test_the_shared_cases_are_unchanged() -> None:
    cases = _cases()
    if os.environ.get("UPDATE_TABLE_EXPORT_CASES"):
        CASES.write_text(
            json.dumps(cases, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    saved = json.loads(CASES.read_text(encoding="utf-8"))
    # Results carry executed_at and duration_ms: compare the tables only.
    assert [(c["name"], c["expected"], c["csv"]) for c in saved] == [
        (c["name"], c["expected"], c["csv"]) for c in cases
    ]
    for case in saved:
        result = PresentedResult.model_validate(case["result"])
        table = shown_table(result)
        raw = shown_table(result, raw=True)
        assert table is not None and raw is not None
        assert {"headings": table.headings, "rows": table.rows} == case["expected"]
        assert {"headings": raw.headings, "rows": raw.rows} == case["csv"]
