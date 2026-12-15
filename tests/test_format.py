"""app/presentation/format.py: Babel display strings per locale, the parser, and present()."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

import pandas as pd
import pytest
from babel.numbers import list_currencies
from hypothesis import given
from hypothesis import strategies as st

from app.presentation.format import (
    DASH,
    format_bool,
    format_count,
    format_currency,
    format_date,
    format_number,
    format_percent,
    format_period,
    format_ratio,
    parse_number,
    present,
)
from tests.analytics.helpers import call, demo, manual, small

LOCALES = ["en-CA", "fr-CA", "en-US", "en-GB"]
NBSP = " "


# ----- formatting per locale -----


@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        ("en-CA", "$1,234.50"),
        ("fr-CA", f"1{NBSP}234,50{NBSP}$"),  # no-break spaces, as app/presentation/CLAUDE.md says
        ("en-US", "CA$1,234.50"),
        ("en-GB", "CA$1,234.50"),
    ],
)
def test_currency_matches_the_claude_md_examples(locale: str, expected: str) -> None:
    assert format_currency(1234.5, locale, "CAD") == expected


@pytest.mark.parametrize(
    ("locale", "count", "percent", "change", "medium_date"),
    [
        ("en-CA", "1,234,567", "25.0%", "+25.0%", "Jan 5, 2026"),
        ("fr-CA", f"1{NBSP}234{NBSP}567", f"25,0{NBSP}%", f"+25,0{NBSP}%", "5 janv. 2026"),
        ("en-US", "1,234,567", "25.0%", "+25.0%", "Jan 5, 2026"),
        ("en-GB", "1,234,567", "25.0%", "+25.0%", "5 Jan 2026"),
    ],
)
def test_counts_percentages_and_dates_per_locale(
    locale: str, count: str, percent: str, change: str, medium_date: str
) -> None:
    assert format_count(1234567, locale) == count
    assert format_percent(25.046, locale) == percent
    assert format_percent(25.046, locale, signed=True) == change
    assert format_date(date(2026, 1, 5), locale) == medium_date
    assert format_date("2026-01-05", locale) == medium_date


@pytest.mark.parametrize("locale", LOCALES)
def test_none_is_a_dash_everywhere(locale: str) -> None:
    for text in (
        format_currency(None, locale, "CAD"),
        format_count(None, locale),
        format_percent(None, locale, signed=True),
        format_number(None, locale),
        format_ratio(None, locale),
        format_date(None, locale),
        format_period(None, "2026-01-31", locale),
        format_bool(None, locale),
    ):
        assert text == DASH
    assert parse_number(DASH, locale) is None


def test_rounding_is_half_up_from_the_decimal_text() -> None:
    assert format_currency(0.125, "en-CA", "CAD") == "$0.13"
    assert format_currency(2.675, "en-CA", "CAD") == "$2.68"
    assert format_percent(0.05, "en-CA") == "0.1%"


def test_signs_only_for_changes_and_never_minus_zero() -> None:
    assert format_currency(-4232.86, "en-CA", "CAD", signed=True) == "-$4,232.86"
    assert format_currency(37143.59, "en-CA", "CAD", signed=True) == "+$37,143.59"
    assert format_currency(37143.59, "en-CA", "CAD") == "$37,143.59"
    assert format_percent(-2.2825, "en-CA", signed=True) == "-2.3%"
    assert format_percent(-0.04, "en-CA", signed=True) == "0.0%"
    assert format_currency(-0.001, "en-CA", "CAD") == "$0.00"


def test_currency_always_has_two_decimals() -> None:
    assert format_currency(1234.5, "en-CA", "JPY") == "JP¥1,234.50"
    assert format_currency(7, "en-GB", "GBP") == "£7.00"


def test_counts_keep_decimals_only_when_not_whole() -> None:
    assert format_count(2016.1106, "en-CA") == "2,016.11"
    assert format_count(12.0, "en-CA") == "12"
    assert format_number(1.5, "en-CA") == "1.5"
    assert format_ratio(0.99052, "fr-CA") == "0,99"


def test_dates_with_times_use_their_own_zone_and_periods_use_intervals() -> None:
    assert format_date("2026-01-05T14:30:00+00:00", "en-CA") == "Jan 5, 2026, 2:30:00 p.m."
    assert format_date(datetime(2026, 1, 5, 9, 0, tzinfo=UTC), "en-GB") == "5 Jan 2026, 09:00:00"
    assert format_date("not a date", "en-CA") == "not a date"
    assert format_period("2026-10-01", "2026-10-31", "en-CA") == "Oct 1–31, 2026"
    assert format_period(date(2026, 10, 1), date(2026, 10, 31), "fr-CA") == "1–31 oct. 2026"
    assert format_bool(True, "fr-CA") == "Oui"
    assert format_bool(False, "en-US") == "No"


# ----- parsing display strings back -----


@pytest.mark.parametrize(
    ("text", "locale", "expected"),
    [
        (f"1{NBSP}234,50{NBSP}$", "fr-CA", "1234.50"),
        ("1 234,50 $", "fr-CA", "1234.50"),  # ordinary spaces, as the model may write them
        ("1 234,50 $", "fr-CA", "1234.50"),  # narrow no-break space
        ("CA$1,234.50", "en-US", "1234.50"),
        ("-$4,232.86", "en-CA", "-4232.86"),
        ("−4,232.86", "en-CA", "-4232.86"),  # a typographic minus
        ("+25.0%", "en-GB", "25.0"),
        (f"-2,3{NBSP}%", "fr-CA", "-2.3"),
        ("1,234,567", "en-CA", "1234567"),
    ],
)
def test_parser_reads_formatted_values(text: str, locale: str, expected: str) -> None:
    assert parse_number(text, locale) == Decimal(expected)


@pytest.mark.parametrize(
    ("text", "locale"),
    [
        ("abc", "en-CA"),
        ("$", "en-CA"),
        ("1.2.3", "en-CA"),
        ("12-3", "en-CA"),
        ("Q3 2024", "en-CA"),  # readiness review L7: was read as 32024
        ("Q3 2024", "fr-CA"),
        ("Q3", "en-CA"),
        ("2024-Q3", "en-CA"),
        ("12 apples", "en-CA"),
        ("Total: $12.00", "en-CA"),
        ("1,23", "en-CA"),  # not this locale's grouping
        ("1 2345,00", "fr-CA"),
        ("--5", "en-CA"),
        ("+-5%", "en-CA"),
    ],
)
def test_parser_refuses_text_that_is_not_one_number(text: str, locale: str) -> None:
    with pytest.raises(ValueError, match="not a formatted number"):
        parse_number(text, locale)


@pytest.mark.parametrize(
    ("text", "locale", "expected"),
    [
        ("CHF 1,234.50", "en-CA", "1234.50"),  # an ISO code, as Babel writes some currencies
        ("1234.50", "en-CA", "1234.50"),  # ungrouped, as the model may write it
        ("$1234.50", "en-US", "1234.50"),
        ("1234,5", "fr-CA", "1234.5"),
        ("JP¥1,234.50", "en-CA", "1234.50"),
        ("£7.00", "en-GB", "7.00"),
    ],
)
def test_parser_accepts_currency_codes_and_ungrouped_numbers(
    text: str, locale: str, expected: str
) -> None:
    assert parse_number(text, locale) == Decimal(expected)


def _rounded(value: float, step: str) -> Decimal:
    with localcontext(prec=400):  # exact for every finite float
        return Decimal(repr(value)).quantize(Decimal(step), rounding=ROUND_HALF_UP) + 0


_amounts = st.floats(allow_nan=False, allow_infinity=False)  # the full finite range


@given(
    value=_amounts,
    locale=st.sampled_from(LOCALES),
    currency=st.sampled_from(["CAD", "USD", "EUR", "GBP", "JPY"]),
)
def test_parsing_formatted_currency_returns_the_rounded_value(
    value: float, locale: str, currency: str
) -> None:
    text = format_currency(value, locale, currency, signed=True)
    assert parse_number(text, locale) == _rounded(value, "0.01")


@given(value=_amounts, locale=st.sampled_from(LOCALES))
def test_parsing_formatted_percentages_returns_the_rounded_value(value: float, locale: str) -> None:
    assert parse_number(format_percent(value, locale, signed=True), locale) == _rounded(
        value, "0.1"
    )


@given(value=st.integers(min_value=-(10**40), max_value=10**40), locale=st.sampled_from(LOCALES))
def test_parsing_formatted_counts_returns_the_value(value: int, locale: str) -> None:
    assert parse_number(format_count(value, locale), locale) == Decimal(value)


@given(value=_amounts, locale=st.sampled_from(LOCALES))
def test_parsing_formatted_numbers_returns_the_rounded_value(value: float, locale: str) -> None:
    assert parse_number(format_number(value, locale), locale) == _rounded(value, "0.01")


@given(value=_amounts, locale=st.sampled_from(LOCALES))
def test_parsing_survives_ordinary_spaces(value: float, locale: str) -> None:
    text = format_currency(value, locale, "CAD").replace(NBSP, " ").replace(" ", " ")
    assert parse_number(text, locale) == _rounded(value, "0.01")


_EXTREMES = [1e26, -1e30, 1e300, sys.float_info.max, -sys.float_info.max, 5e-324, 1e-300]


@pytest.mark.parametrize("value", _EXTREMES)
@pytest.mark.parametrize("locale", LOCALES)
def test_any_finite_value_formats_exactly_and_never_raises(value: float, locale: str) -> None:
    """Readiness review M2: the default 28-digit decimal context raised from about 1e26."""
    assert parse_number(format_currency(value, locale, "CAD", signed=True), locale) == _rounded(
        value, "0.01"
    )
    assert parse_number(format_number(value, locale), locale) == _rounded(value, "0.01")
    assert parse_number(format_percent(value, locale, signed=True), locale) == _rounded(
        value, "0.1"
    )
    assert parse_number(format_count(value, locale), locale) == (
        _rounded(value, "1") if value == int(value) else _rounded(value, "0.01")
    )
    assert format_ratio(value, locale)


def test_present_shows_a_huge_value_instead_of_failing() -> None:
    ctx = manual(pd.DataFrame({"amount": [1.5, 1e30]}), {"amount": "decimal"})
    result = call("aggregate_metric", ctx, metric={"column": "amount", "agg": "max"})
    display = present(result, "fr-CA", "CAD").display
    assert display.values["value"] == NBSP.join(["1"] + ["000"] * 10)  # 1e30, exactly


# ----- present() -----


def test_present_adds_display_strings_and_keeps_raw_values() -> None:
    result = call(
        "compare_periods",
        demo(),
        metric={"column": "sales_amount", "agg": "sum"},
        period_a={"start": "2026-10-01", "end": "2026-10-31"},  # October: a fixed month
        period_b={"start": "2025-10-01", "end": "2025-10-31"},
    )
    presented = present(result, "fr-CA", "CAD")
    assert presented.data == result.data  # raw values untouched
    assert presented.chart_spec.locale == "fr-CA"
    assert presented.chart_spec.currency == "CAD"
    assert presented.chart_spec.unit == "currency"
    kpi = presented.display.kpi
    assert kpi is not None
    assert kpi.value == f"185{NBSP}445,03{NBSP}$"
    assert kpi.change == f"+37{NBSP}143,59{NBSP}$"
    assert kpi.pct_change == f"+25,0{NBSP}%"
    assert kpi.period == "1–31 oct. 2026"
    assert kpi.base_period == "1–31 oct. 2025"
    assert presented.display.values["period_b.rows"] == "974"


def test_present_formats_table_cells_and_chart_point_labels() -> None:
    result = call(
        "group_by_dimension",
        demo(),
        dimension="store_location",
        metric={"column": "sales_amount", "agg": "sum"},
    )
    display = present(result, "en-CA", "CAD").display
    assert display.table is not None
    assert display.table.columns == ["key", "value", "rows", "share_pct"]
    assert display.table.rows[0] == ["Mississauga", "$1,104,828.61", "7,033", "36.8%"]
    assert display.point_labels[0] == "$1,104,828.61"
    assert len(display.point_labels) == len(result.data["rows"])
    assert display.kpi is None
    assert display.values == {"groups": "4"}


def test_present_formats_period_keys_as_dates() -> None:
    result = call(
        "outlier_check",
        demo(),
        metric={"column": "sales_amount", "agg": "sum"},
        grain="day",
        date_range={"preset": "last_quarter"},
    )
    display = present(result, "en-GB", "CAD").display
    assert display.table is not None
    assert display.table.rows[0][:2] == ["22 Jul 2026", "CA$19,877.95"]
    assert display.values["bounds.upper"] == "CA$10,891.44"
    assert display.date_range == "1 Jul – 30 Sept 2026"


def test_present_shows_missing_values_as_a_dash() -> None:
    result = call(
        "aggregate_metric",
        small(),
        metric={"column": "sales", "agg": "mean"},
        filters=[{"column": "store", "op": "eq", "value": "Z"}],
    )
    assert result.data == {"value": None}
    display = present(result, "en-US", "USD").display
    assert display.values == {"value": DASH}
    assert display.kpi is not None and display.kpi.value == DASH


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        (
            "duplicate_report",
            {"subset": ["product_id", "transaction_date"]},
            {"duplicate_pct": "29.5%"},
        ),
        ("dataset_overview", {}, {"date_coverage.start": "Jun 1, 2025"}),
        ("correlation_check", {"x": "unit_price", "y": "quantity"}, {"coefficient": "0.00"}),
        ("missingness_report", {}, {"columns_with_missing": "0"}),
    ],
)
def test_present_handles_every_result_shape(
    tool: str, arguments: dict[str, Any], expected: dict[str, str]
) -> None:
    presented = present(call(tool, demo(), **arguments), "en-US", "CAD")
    for key, text in expected.items():
        assert presented.display.values[key] == text
    if presented.chart_spec.type == "scatter":
        assert presented.display.point_labels == []
        assert presented.display.table is None


@pytest.mark.parametrize("locale", LOCALES)
def test_every_currency_round_trips_through_the_stricter_parser(locale: str) -> None:
    """A business may use any ISO currency; some symbols are letters only (FCFA, "$ US")."""
    for code in sorted(list_currencies()):
        text = format_currency(-1234.5, locale, code, signed=True)
        assert parse_number(text, locale) == Decimal("-1234.50"), (code, text)


# ----- TD-039: date metrics and date group keys in the locale's medium format -----


def _types() -> dict[str, str]:
    return {c.column_name: c.inferred_type for c in demo().data.columns}


@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        ("en-CA", "Nov 30, 2026"),
        ("fr-CA", "30 nov. 2026"),
        ("en-US", "Nov 30, 2026"),
        ("en-GB", "30 Nov 2026"),
    ],
)
def test_a_date_metric_shows_as_a_medium_date(locale: str, expected: str) -> None:
    result = call("aggregate_metric", demo(), metric={"column": "transaction_date", "agg": "max"})
    display = present(result, locale, "CAD", _types()).display
    assert display.values["value"] == expected
    assert display.kpi is not None and display.kpi.value == expected
    # Without the column types the old ISO text stays (the caller decides).
    assert present(result, locale, "CAD").display.values["value"] == "2026-11-30"


def test_a_date_comparison_shows_dates_and_the_change_in_days() -> None:
    result = call(
        "compare_periods",
        demo(),
        metric={"column": "transaction_date", "agg": "max"},
        period_a={"start": "2026-10-01", "end": "2026-10-31"},  # October: a fixed month
        period_b={"start": "2025-10-01", "end": "2025-10-31"},
    )
    display = present(result, "en-CA", "CAD", _types()).display
    assert display.values["period_a.value"] == "Oct 31, 2026"
    assert display.values["period_b.value"] == "Oct 31, 2025"
    assert display.values["change"] == "+365"
    assert display.values["pct_change"] == DASH


def test_counting_a_date_column_stays_a_number() -> None:
    result = call("aggregate_metric", demo(), metric={"column": "transaction_date", "agg": "count"})
    assert present(result, "en-CA", "CAD", _types()).display.values["value"] == "19,883"


def test_group_keys_of_a_date_dimension_show_as_dates() -> None:
    result = call(
        "top_bottom_n",
        demo(),
        metric={"column": "sales_amount", "agg": "sum"},
        dimension="transaction_date",
        n=3,
    )
    table = present(result, "fr-CA", "CAD", _types()).display.table
    assert table is not None
    first_key = table.rows[0][table.columns.index("key")]
    assert first_key == format_date(result.data["rows"][0]["key"], "fr-CA")
    assert "-" not in first_key  # not ISO text


def test_time_series_of_a_date_metric_shows_dates() -> None:
    result = call(
        "time_series_summary",
        demo(),
        metric={"column": "transaction_date", "agg": "min"},
        grain="quarter",
    )
    display = present(result, "en-GB", "CAD", _types()).display
    assert display.values["summary.min"] == "1 Jun 2025"
    assert display.table is not None
    assert display.table.rows[0][display.table.columns.index("value")] == "1 Jun 2025"


# ----- symbols that end in a letter or a period get a no-break space -----

_SYMBOL_CASES = [
    ("en-CA", "XAF", -1234.5, False, "-FCFA\u00a01,234.50"),
    ("en-CA", "XAF", 1234.5, True, "+FCFA\u00a01,234.50"),
    ("en-US", "XOF", 185445.03, False, "F\u202fCFA\u00a0185,445.03"),
    ("en-GB", "XOF", -2, True, "-F\u202fCFA\u00a02.00"),
    ("en-CA", "CHF", 12, False, "CHF\u00a012.00"),
    ("en-GB", "NGN", 1234.5, True, "+NGN\u00a01,234.50"),
    ("en-US", "XCG", -1, False, "-Cg.\u00a01.00"),
    ("en-CA", "XCG", 1, False, "Cg\u00a01.00"),
    # Unchanged: symbols ending in a currency sign, and fr-CA (number first).
    ("en-CA", "CAD", -1234.5, False, "-$1,234.50"),
    ("en-US", "CAD", 1234.5, True, "+CA$1,234.50"),
    ("en-CA", "USD", 1234.5, False, "US$1,234.50"),
    ("en-GB", "EUR", 1234.5, False, "\u20ac1,234.50"),
    ("fr-CA", "XAF", -1234.5, False, "-1\u00a0234,50\u00a0XAF"),
    ("fr-CA", "USD", 1234.5, True, "+1\u00a0234,50\u00a0$\u00a0US"),
]


@pytest.mark.parametrize(("locale", "currency", "value", "signed", "expected"), _SYMBOL_CASES)
def test_a_letter_or_period_symbol_is_spaced_from_the_number(
    locale: str, currency: str, value: float, signed: bool, expected: str
) -> None:
    assert format_currency(value, locale, currency, signed=signed) == expected


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA", "en-US", "en-GB"])
def test_every_currency_string_reads_back(locale: str) -> None:
    from babel import numbers as babel_numbers

    for currency in babel_numbers.list_currencies():
        for value in (-1234567.891, 0.5, 185445.03):
            for signed in (False, True):
                text = format_currency(value, locale, currency, signed=signed)
                assert parse_number(text, locale) == _rounded(value, "0.01"), (currency, text)
