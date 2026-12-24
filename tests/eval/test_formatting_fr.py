"""The free formatting check (PRD 4.3): every answer-key result presented in en-CA and fr-CA.

No Claude call: the display strings that answers must quote are checked here for both
locales. Each value parses back (with the same locale) to the answer key, rounded as shown,
and the KPI card, the table and the chart labels carry identical strings.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import pytest

from app.presentation.format import parse_number, present
from eval.items import answer_key
from tests.analytics.helpers import call, dataset, demo
from tests.enrich_helpers import demo_eval_enriched

KEY = answer_key()
LOCALES = ("en-CA", "fr-CA")
FR_BAD = re.compile(r"\d,\d{3}(?!\d)|\d\.\d")  # en-CA grouping or a decimal point


def presented(item_id: str, locale: str) -> Any:
    item = KEY[item_id]
    if item.get("dataset") == "demo_enriched":
        enriched = demo_eval_enriched()
        ctx = dataset(enriched.frame, enriched.columns)
    else:
        ctx = demo()
    types = {c.column_name: c.inferred_type for c in ctx.data.columns}
    return present(call(item["tool"], ctx, **item["params"]), locale, "CAD", types)


def close(text: str, locale: str, expected: float) -> bool:
    parsed = parse_number(text, locale)
    if parsed is None:
        return False
    places = -parsed.as_tuple().exponent if parsed.as_tuple().exponent < 0 else 0  # type: ignore[operator]
    return parsed == round(Decimal(str(expected)), int(places))


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("item_id", ["S01", "S02", "S03", "S05", "S06", "S07"])
def test_single_values_parse_back_to_the_key(item_id: str, locale: str) -> None:
    shown = presented(item_id, locale).display
    assert shown.kpi is not None and shown.kpi.value == shown.values["value"]
    assert close(shown.values["value"], locale, KEY[item_id]["expected"]["value"])


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("item_id", ["S08", "S09", "S11", "S12", "S13", "S14", "S15", "S17"])
def test_table_and_chart_labels_are_identical_and_match_the_key(item_id: str, locale: str) -> None:
    shown = presented(item_id, locale).display
    assert shown.table is not None
    column = shown.table.columns.index("value")
    cells = [row[column] for row in shown.table.rows]
    assert shown.point_labels == cells
    for cell, row in zip(cells, KEY[item_id]["expected"]["rows"], strict=False):
        assert close(cell, locale, row["value"]), (cell, row)


@pytest.mark.parametrize("locale", LOCALES)
def test_a_comparison_kpi_matches_the_key(locale: str) -> None:
    shown = presented("S19", locale).display
    expected = KEY["S19"]["expected"]
    assert shown.kpi is not None and shown.kpi.value == shown.values["period_a.value"]
    assert close(shown.values["period_a.value"], locale, expected["value_a"])
    assert close(shown.kpi.change or "", locale, expected["change"])


@pytest.mark.parametrize("item_id", [k for k in KEY])
def test_fr_ca_strings_use_french_separators(item_id: str) -> None:
    shown = presented(item_id, "fr-CA").display
    numeric = [*shown.values.values(), *shown.point_labels]
    if shown.table is not None:
        numeric += [cell for row in shown.table.rows for cell in row]
    for text in numeric:
        if re.fullmatch(r"P\d+, \d{4}-\d{2}-\d{2}", text):  # duplicate-report key values
            continue
        assert not FR_BAD.search(text), (item_id, text)
