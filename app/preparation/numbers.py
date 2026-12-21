"""convert_to_numeric for one value: currency marks, separators and accounting negatives.

Never across currencies: a value marked with a currency other than the business's own (its
ISO code, or its symbol in the business locale or in English) is not converted, and is
counted apart ("3 values in another currency"). Without a business currency, any currency
mark fails.

Separators: thousands separators and decimal commas follow the clear evidence of the value
("1,234,567", "1,234.50", "12,5", "1.234,50"); a value that fits both ("1,234", "1.234") is read
with the business locale's decimal symbol. Numbers of more than 15 significant digits fail
(a float would change them). Spaces (also no-break spaces) are dropped. "(12.00)" is the
accounting form of -12.00.

The result is plain number text ("1234.5", "-12", "1200"), read back by the profiler's type
inference, so a converted column gets the same type an uploaded column of plain numbers would.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum
from functools import cache

from babel.numbers import get_currency_symbol, get_decimal_symbol, list_currencies

_SPACES = re.compile(r"\s+")  # Unicode spaces: also no-break and narrow ones
# Anything that is not a digit, separator, sign or bracket: "$", "US$", "CAD", "€", "kg", "%".
_MARK = re.compile(r"[^0-9.,()+\-]+")
_SPLIT_NUMBER = re.compile(r"[0-9.,] +[0-9.,]")
_PLAIN = re.compile(r"[0-9]+(?:\.[0-9]+)?|\.[0-9]+")
_THOUSANDS = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?")
_DOT_THOUSANDS_COMMA_DECIMAL = re.compile(r"[0-9]{1,3}(?:\.[0-9]{3})+,[0-9]+")
_COMMA_DECIMAL = re.compile(r"[0-9]+,[0-9]+")
_DOT_THOUSANDS = re.compile(r"[0-9]{1,3}(?:\.[0-9]{3})+")
_ISO_CODE = re.compile(r"[A-Z]{3}")
_MAX_DIGITS = 15  # whole numbers beyond this stay exact only as text


class Outcome(Enum):
    CONVERTED = "converted"
    FAILED = "failed"
    OTHER_CURRENCY = "other_currency"


@dataclass(frozen=True)
class Converted:
    outcome: Outcome
    text: str | None  # the number as plain text, None unless converted


@dataclass(frozen=True)
class CurrencyRule:
    own_marks: frozenset[str]  # upper-case marks of the business currency
    decimal_comma: bool  # the business locale writes 12,5


@cache
def currency_rule(currency: str | None, locale: str) -> CurrencyRule:
    babel_locale = locale.replace("-", "_")
    comma = get_decimal_symbol(babel_locale) == ","
    if not currency:
        return CurrencyRule(frozenset(), comma)
    code = currency.upper()
    # Its symbol in the business locale and in English as written in Canada and elsewhere
    # ("$", "CA$", "US$"), and its ISO code.
    marks = {code} | {get_currency_symbol(code, loc) for loc in (babel_locale, "en", "en_CA")}
    return CurrencyRule(frozenset(m.upper() for m in marks), comma)


@cache
def _iso_codes() -> frozenset[str]:
    return frozenset(list_currencies())


def _is_currency_mark(mark: str) -> bool:
    if any(unicodedata.category(c) == "Sc" for c in mark):
        return True
    return bool(_ISO_CODE.fullmatch(mark.upper())) and mark.upper() in _iso_codes()


def _number_text(body: str, rule: CurrencyRule) -> str | None:
    """Plain number text for a body of digits and separators, or None."""
    if _PLAIN.fullmatch(body) and not (rule.decimal_comma and _DOT_THOUSANDS.fullmatch(body)):
        plain = body
    elif rule.decimal_comma and _DOT_THOUSANDS.fullmatch(body):
        plain = body.replace(".", "")  # "1.234" in a decimal-comma locale
    elif _DOT_THOUSANDS_COMMA_DECIMAL.fullmatch(body):
        plain = body.replace(".", "").replace(",", ".")
    elif _THOUSANDS.fullmatch(body) and _COMMA_DECIMAL.fullmatch(body):
        plain = body.replace(",", ".") if rule.decimal_comma else body.replace(",", "")
    elif _THOUSANDS.fullmatch(body):
        plain = body.replace(",", "")
    elif _COMMA_DECIMAL.fullmatch(body):
        plain = body.replace(",", ".")
    else:
        return None
    digits = plain.replace(".", "").lstrip("0") or "0"
    if len(digits.rstrip("0") if "." in plain else digits) > _MAX_DIGITS:
        return None  # beyond what a number keeps exactly
    if "." not in plain:
        return digits
    return repr(float(plain))


def _strip_sign(text: str) -> tuple[str, bool] | None:
    negative = False
    if text.startswith("(") or text.endswith(")"):
        if not (text.startswith("(") and text.endswith(")")):
            return None
        text, negative = text[1:-1].strip(), True
    if text.startswith(("-", "+")):
        if negative:
            return None
        negative, text = text[0] == "-", text[1:]
    elif text.endswith("-") and not negative:
        negative, text = True, text[:-1]
    return text, negative


def convert_value(value: str, rule: CurrencyRule) -> Converted:
    """One cell of a text column as plain number text, or why it cannot be converted."""
    text = _SPACES.sub("", value)
    marks = _MARK.findall(text)
    if marks:
        own = [m for m in marks if m.upper() in rule.own_marks]  # also letter symbols ("kr")
        currency = own + [m for m in marks if m not in own and _is_currency_mark(m)]
        if len(currency) != len(marks):
            return Converted(Outcome.FAILED, None)  # letters or signs that are not a currency
        if any(m.upper() not in rule.own_marks for m in currency):
            other = bool(rule.own_marks)
            return Converted(Outcome.OTHER_CURRENCY if other else Outcome.FAILED, None)
        spaced = _MARK.sub(" ", text)
        if _SPLIT_NUMBER.search(spaced):
            return Converted(Outcome.FAILED, None)  # a mark inside the number ("12$34")
        text = spaced.replace(" ", "")
    signed = _strip_sign(text)
    if signed is None:
        return Converted(Outcome.FAILED, None)
    body, negative = signed
    number = _number_text(body, rule)
    if number is None:
        return Converted(Outcome.FAILED, None)
    if negative and number.strip("0.") != "":
        number = "-" + number
    return Converted(Outcome.CONVERTED, number)
