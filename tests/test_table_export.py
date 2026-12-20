"""The exported table and its cells (app/presentation/table_export.py).

shown_table() ports the website's table rules (retailinsight-web src/lib/analyst-result.ts and
analyst-outlier.ts). tests/fixtures/table_export_cases.json pins its output for real results
of the demo data; the same cases go into the website's own test (Lovable prompt), so a change
on either side shows up (until the API sends the headings, TD-075). Regenerate the file only for
an intended change: UPDATE_TABLE_EXPORT_CASES=1 uv run pytest tests/test_table_export.py.
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from app.presentation.format import present
from app.presentation.table_export import (
    HeadedTable,
    is_formatted_number,
    protect_cell,
    readable_key,
    shown_table,
    to_csv,
)
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo

CASES = Path(__file__).parent / "fixtures" / "table_export_cases.json"
SALES = {"column": "sales_amount", "agg": "sum"}


def presented(name: str, locale: str = "en-CA", **arguments: Any) -> PresentedResult:
    ctx = demo()
    types = {c.column_name: c.inferred_type for c in ctx.data.columns}
    return present(call(name, ctx, **arguments), locale, "CAD", types)  # type: ignore[arg-type]


# ----- formula protection (owner cases first) -----


@pytest.mark.parametrize(
    ("cell", "locale", "kept"),
    [
        ("-2+3", "en-CA", False),
        ("-SUM(A1)", "en-CA", False),
        ("\u22124\u00a0232,86\u00a0$", "fr-CA", True),  # Unicode minus: not a formula start
        ("-$4,232.86", "en-CA", True),
        ("-4\u00a0232,86\u00a0$", "fr-CA", True),  # as format.py writes it
        ("-4\u202f232,86\u202f$", "fr-CA", True),  # narrow no-break spaces
        ("-2.3%", "en-CA", True),
        ("-2,3\u00a0%", "fr-CA", True),
        ("+$5.00", "en-CA", True),
        ("-1,234.5", "en-CA", True),
        ("-3", "en-CA", True),
        ("-$4,232.86", "fr-CA", False),  # another locale's form
        ("-4 232,86 $", "fr-CA", False),  # ordinary spaces: not the app's form
        ("-$4,232.861", "en-CA", False),
        ("-US$4,232.86", "en-CA", False),  # not the answer's currency (CAD)
        ("- 5", "en-CA", False),
        ("-5 apples", "en-CA", False),
        ('=HYPERLINK("x")', "en-CA", False),
        ("+1+1", "en-CA", False),
        ("@SUM(A1)", "en-CA", False),
        ("\tx", "en-CA", False),
        ("\rx", "en-CA", False),
        ("=1", "en-CA", False),
        ("Montréal", "fr-CA", True),
        ("Café – Toronto", "en-CA", True),
        ("", "en-CA", True),
    ],
)
def test_formula_protection(cell: str, locale: str, kept: bool) -> None:
    assert protect_cell(cell, locale, "CAD") == (cell if kept else "'" + cell)


@pytest.mark.parametrize(
    "cell",
    [
        "Shoes;=cmd|' /C calc'!A0",  # a ";" spreadsheet would start a cell at "="
        "x\t=1+1",
        "x; +1",
        "Ottawa,@SUM(A1)",
    ],
)
def test_a_formula_after_a_separator_inside_a_cell_is_protected(cell: str) -> None:
    # security review M1: Excel with ";" as its list separator (fr-CA) splits there.
    assert protect_cell(cell, "fr-CA", "CAD") == "'" + cell


@pytest.mark.parametrize(
    "cell",
    [" =1", "\u00a0=1", "\uff1d1", "Café; Toronto", "4\u00a0232,86\u00a0$"],
)
def test_text_that_cannot_start_a_formula_stays_as_it_is(cell: str) -> None:
    # A leading space, no-break space or full-width equals sign is not read as a formula.
    assert protect_cell(cell, "fr-CA", "CAD") == cell


def test_every_cell_is_quoted_and_headings_are_protected() -> None:
    table = HeadedTable(["=Region", "Ventes"], [["Shoes;=1+1", "x"]])
    text = to_csv(table, "fr-CA", "CAD")[3:].decode("utf-8")
    assert text == '"\'=Region","Ventes"\r\n"\'Shoes;=1+1","x"\r\n'


def test_only_the_apps_own_number_forms_count_as_numbers() -> None:
    assert is_formatted_number("-$4,232.86", "en-CA", "CAD")
    assert not is_formatted_number("-$4232.86", "en-CA", "CAD")  # no grouping
    assert not is_formatted_number("-4,232.86 $", "en-CA", "CAD")


def test_the_file_is_utf8_with_a_bom_and_crlf() -> None:
    table = HeadedTable(["Ville", "Ventes"], [["Montréal", "-4\u00a0232,86\u00a0$"], ["=1", "x"]])
    content = to_csv(table, "fr-CA", "CAD")
    assert content.startswith(b"\xef\xbb\xbf")
    text = content[3:].decode("utf-8")
    assert text.endswith("\r\n")
    assert list(csv.reader(io.StringIO(text, newline=""))) == [
        ["Ville", "Ventes"],
        ["Montréal", "-4\u00a0232,86\u00a0$"],
        ["'=1", "x"],
    ]


# ----- the shown table -----


def test_readable_keys_follow_the_website() -> None:
    assert readable_key("product_name") == "Product name"
    assert readable_key("salesAmount") == "Sales amount"
    assert readable_key("__") == "__"


def test_a_grouped_table_names_its_first_column_after_the_grouping() -> None:
    result = presented("group_by_dimension", metric=SALES, dimension="store_location")
    table = shown_table(result)
    assert table is not None and result.display.table is not None
    assert table.headings[0] == "Store location"
    assert table.rows == result.display.table.rows


def test_an_outlier_table_has_no_asked_column_and_says_high_or_low() -> None:
    result = presented("outlier_check", metric=SALES, grain="day")
    table = shown_table(result)
    assert table is not None
    # A sum keeps "Value" (the website names only other aggregations); direction -> Unusual?
    assert table.headings == ["Day", "Value", "Rows", "Unusual?"]
    assert table.rows and {r[3] for r in table.rows} <= {"High", "Low"}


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


def test_an_empty_result_has_no_table() -> None:
    result = presented(
        "group_by_dimension",
        metric=SALES,
        dimension="store_location",
        filters=[{"column": "store_location", "op": "eq", "value": "Nowhere"}],
    )
    assert result.status == "empty" and shown_table(result) is None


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
        assert table is not None, name
        cases.append(
            {
                "name": name,
                "result": result.model_dump(mode="json"),
                "expected": {"headings": table.headings, "rows": table.rows},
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
    # Results carry executed_at and duration_ms: compare the expected tables only.
    assert [(c["name"], c["expected"]) for c in saved] == [
        (c["name"], c["expected"]) for c in cases
    ]
    for case in saved:
        result = PresentedResult.model_validate(case["result"])
        table = shown_table(result)
        assert table is not None
        assert {"headings": table.headings, "rows": table.rows} == case["expected"]
