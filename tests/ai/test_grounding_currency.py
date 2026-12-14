"""Grounding with every currency Babel knows, in the four business locales.

A correct answer copies a display string exactly (or with ordinary spaces in place of the
no-break ones) and passes; a changed digit, a dropped sign or another currency's symbol
fails. Ordinary words that are also ISO codes ("top", "all", "sur") are not currencies.
"""

from __future__ import annotations

import re
from functools import cache

import pytest
from babel import numbers as babel_numbers

from app.ai.grounding import WORD_CODES, check_grounding
from app.presentation.format import format_currency, parse_number, present
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo

LOCALES = ["en-CA", "fr-CA", "en-US", "en-GB"]
CURRENCIES = sorted(babel_numbers.list_currencies())
SALES = {"column": "sales_amount", "agg": "sum"}
NBSP, NNBSP = " ", " "


@cache
def _comparison() -> object:
    return call(
        "compare_periods",
        demo(),
        metric=SALES,
        period_a={"preset": "last_month"},
        period_b={"start": "2025-10-01", "end": "2025-10-31"},
    )


def _presented(locale: str, currency: str) -> PresentedResult:
    return present(_comparison(), locale, currency)  # type: ignore[arg-type]


def _ok(text: str, result: PresentedResult) -> bool:
    return check_grounding([text], result).ok


def _ordinary_spaces(text: str) -> str:
    return text.replace(NBSP, " ").replace(NNBSP, " ")


def _other(currency: str) -> str:
    return "GBP" if currency == "EUR" else "EUR"


def _bump_last_digit(text: str) -> str:
    i = max(i for i, ch in enumerate(text) if ch.isdigit())
    return text[:i] + str((int(text[i]) + 1) % 10) + text[i + 1 :]


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("currency", CURRENCIES)
def test_every_currency_display_string_passes_and_wrong_ones_fail(
    currency: str, locale: str
) -> None:
    result = _presented(locale, currency)
    amount = result.display.values["period_a.value"]
    change = result.display.values["change"]  # signed: "+" or "-"
    assert change[:1] in "+-"
    # Copied exactly, and with ordinary spaces.
    sentence = f"Sales were {amount}, a change of {change}."
    assert _ok(sentence, result), check_grounding([sentence], result).problems
    assert _ok(_ordinary_spaces(sentence), result)
    # A changed digit, a dropped sign, another currency (glued as formatted, and spaced).
    assert not _ok(f"Sales were {_bump_last_digit(amount)}.", result)
    assert not _ok(f"A change of {change[1:]}.", result)
    value = parse_number(amount, locale)
    other = format_currency(value, locale, _other(currency))
    assert not _ok(f"Sales were {other}.", result)
    symbol = babel_numbers.get_currency_symbol(_other(currency), locale=locale.replace("-", "_"))
    number = re.search(r"\d[\d.,\s]*\d", amount)
    assert number is not None
    spaced = f"{number.group()} {symbol}" if locale == "fr-CA" else f"{symbol} {number.group()}"
    assert not _ok(f"Sales were {spaced}.", result)


@pytest.mark.parametrize("currency", ["XAF", "XOF"])
def test_the_reported_cases_pass_copied_exactly(currency: str) -> None:
    result = _presented("en-CA", currency)
    amount = result.display.values["period_a.value"]
    assert NBSP in amount  # "FCFA 185,445.03" / "F CFA 185,445.03" with a no-break space
    assert _ok(f"Total sales last month were {amount}.", result)


@pytest.mark.parametrize(
    ("currency", "symbol"), [("XAF", "FCFA"), ("XOF", f"F{NNBSP}CFA"), ("XOF", "F CFA")]
)
def test_the_two_cfa_francs_are_different_currencies(currency: str, symbol: str) -> None:
    result = _presented("en-CA", "XOF" if currency == "XAF" else "XAF")
    amount = result.display.values["period_a.value"]
    number = amount.split(NBSP, 1)[1]
    assert not _ok(f"Sales were {symbol}{NBSP}{number}.", result)


def test_letters_glued_to_the_number_still_fail() -> None:
    result = _presented("en-CA", "XAF")
    glued = result.display.values["period_a.value"].replace(NBSP, "")
    assert not _ok(f"Sales were {glued}.", result)


# ----- ordinary words that are also ISO codes -----


@cache
def _rows() -> PresentedResult:
    result = call("top_bottom_n", demo(), metric=SALES, dimension="store_location", n=5)
    return present(result, "en-CA", "CAD")


@cache
def _french_rows() -> PresentedResult:
    result = call("top_bottom_n", demo(), metric=SALES, dimension="store_location", n=5)
    return present(result, "fr-CA", "CAD")


@pytest.mark.parametrize("sentence", ["The 5 top categories are shown.", "These 5 all sell well."])
def test_ordinary_words_after_a_count_are_not_currencies(sentence: str) -> None:
    assert _ok(sentence, _rows()), check_grounding([sentence], _rows()).problems


@pytest.mark.parametrize(
    "sentence", ["Les 5 premiers magasins sont classés.", "Ces 5 sur la liste se vendent bien."]
)
def test_french_words_after_a_count_are_not_currencies(sentence: str) -> None:
    assert _ok(sentence, _french_rows()), check_grounding([sentence], _french_rows()).problems


@pytest.mark.parametrize("sentence", ["5 USD were sold.", "5 usd were sold.", "These 5 TOP."])
def test_a_real_code_after_a_count_still_fails(sentence: str) -> None:
    assert not _ok(sentence, _rows())


def test_word_codes_are_iso_codes() -> None:
    codes = {c.casefold() for c in CURRENCIES}
    assert codes >= WORD_CODES


# ----- security review of this step: M3, L1, L2 -----


def test_an_amount_labelled_with_a_second_currency_fails() -> None:
    result = _presented("en-CA", "CAD")
    amount = result.display.values["period_a.value"]  # "$185,445.03"
    assert _ok(f"Sales were {amount} CAD.", result)
    assert not _ok(f"Sales were {amount} USD.", result)
    us = _presented("en-US", "CAD")
    assert not _ok(f"Sales were {us.display.values['period_a.value']} EUR.", us)


def test_another_currencys_symbol_before_a_plain_value_fails() -> None:
    result = _presented("en-CA", "CAD")
    rows = result.display.values["period_b.rows"]  # a plain count, allowed as a number
    assert _ok(f"There were {rows} sales in October 2025.", result)
    assert not _ok(f"Costs were US$ {rows}.", result)
    assert not _ok(f"Costs were EUR {rows}.", result)


def test_the_mark_table_is_the_same_in_every_process() -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = (
        "import hashlib; from app.ai.grounding import _mark_codes; "
        "print(hashlib.sha256(str(_mark_codes('fr-CA')).encode()).hexdigest())"
    )
    root = Path(__file__).resolve().parents[2]
    outputs = set()
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        done = subprocess.run(  # noqa: S603 - this interpreter and our own module
            [sys.executable, "-c", code],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        outputs.add(done.stdout)
    assert len(outputs) == 1


# ----- code review of this step -----


def test_a_spaced_symbol_before_a_glued_sign_is_read_as_the_currency() -> None:
    result = _presented("en-CA", "XAF")
    change = result.display.values["change"]  # "+FCFA 37,143.59" with a no-break space
    number = change.split(NBSP, 1)[1]
    assert _ok(f"A change of FCFA {change[0]}{number}.", result)
    assert not _ok(f"A change of FCFA {number}.", result)  # the sign is still required


def test_letter_symbols_with_an_inner_space_match_only_in_their_case() -> None:
    result = _rows()
    assert _ok("These 5 f cfa stores.", result)  # not XOF's "F CFA" in another case


@pytest.mark.parametrize("sentence", ["The top product sold 5 kgs.", "Only 5 std items."])
def test_unit_words_that_are_iso_codes_are_not_currencies(sentence: str) -> None:
    assert _ok(sentence, _rows()), check_grounding([sentence], _rows()).problems
