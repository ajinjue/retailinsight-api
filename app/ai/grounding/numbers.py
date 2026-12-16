"""Reading numbers as written: currency marks, signs, types and amount words."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from typing import Any

from babel import Locale
from babel import numbers as babel_numbers

from app.ai.grounding.text import _S, _SIGNS, _SP, _SPACES
from app.presentation.format import parse_number

# ISO 4217 codes (Babel's list, current and historic) that are also ordinary English or
# French words or unit abbreviations ("kgs", "std"): a currency only in capitals ("5 TOP",
# never "5 top").
WORD_CODES = frozenset(
    {
        "all", "arm", "bad", "bam", "ban", "bel", "bob", "cad", "cup", "gel", "ils", "mad",
        "mop", "mur", "pen", "rub", "sit", "sos", "sur", "top", "try", "yum", "cop", "kgs",
        "std",
    }
)  # fmt: skip
_CURRENCY_CHARS = frozenset("$€£¥¤₹₩₽")
_YEARS = range(1900, 2101)


@dataclass(frozen=True)
class _Number:
    value: Decimal
    kind: str  # "currency", "percent" or "plain"
    signed: bool  # written with an explicit + or -


def _has(text: str, test: Any) -> bool:
    return any(test(ch) for ch in text)


def _norm(mark: str) -> str:
    return " ".join(mark.split()).casefold()


@cache
def _mark_codes(locale: str) -> tuple[tuple[str, str], ...]:
    """Every currency mark of the locale as Babel writes it (ISO codes, then symbols), with
    its currency code. A symbol that is also another currency's code keeps the code's meaning."""
    loc = Locale.parse(locale.replace("-", "_"))
    codes = sorted(babel_numbers.list_currencies())  # a set: fix the order (review L2)
    marks: dict[str, str] = {_norm(code): code for code in codes}
    originals: dict[str, str] = {code: code for code in codes}
    for code in codes:
        symbol = babel_numbers.get_currency_symbol(code, locale=loc)
        if symbol and _norm(symbol) not in marks:
            marks[_norm(symbol)] = code
            originals[symbol] = code
    return tuple(originals.items())


def _exact_case(mark: str) -> bool:
    """Marks that could be ordinary text in another case: word codes ("TOP") and symbols
    made of letters other than a three-letter code ("FCFA", "Cg.", fr-CA "F")."""
    letters = "".join(mark.split()).replace(".", "")  # every kind of space
    code = len(mark) == 3 and mark.isalpha() and mark.isupper()
    return mark.casefold() in WORD_CODES or (letters.isalpha() and not code)


def _mark_regex(mark: str) -> str:
    """A mark with any one space where it has one, in any case unless _exact_case."""
    body = _SP.join(re.escape(part) for part in mark.split())
    return body if _exact_case(mark) else f"(?i:{body})"


def _alternation(marks: Iterable[str]) -> str:
    return "|".join(_mark_regex(m) for m in sorted(marks, key=len, reverse=True))


@cache
def _any_mark(locale: str) -> re.Pattern[str]:
    return re.compile(_alternation(m for m, _ in _mark_codes(locale)))


@cache
def _code_of(locale: str) -> dict[str, str]:
    return {_norm(m): code for m, code in _mark_codes(locale)}


def _mark(text: str, locale: str) -> str | None:
    """The currency code of a mark written exactly as text, or None."""
    found = _any_mark(locale).fullmatch(text)
    return _code_of(locale).get(_norm(found.group())) if found else None


@cache
def _mark_before(locale: str) -> re.Pattern[str]:
    """Any currency mark (inner spaces included), then one space, just before a number."""
    return re.compile(
        rf"(?<![^\s(\[\"'«])(?P<sign>[{re.escape(_SIGNS)}]?)"
        rf"(?P<mark>{_any_mark(locale).pattern}){_SP}$"
    )


@cache
def _own_marks(locale: str, currency: str) -> frozenset[str]:
    loc = Locale.parse(locale.replace("-", "_"))
    return frozenset({_norm(currency), _norm(babel_numbers.get_currency_symbol(currency, loc))})


@cache
def _mark_after(locale: str) -> re.Pattern[str]:
    """Any currency mark (inner spaces included) after a number and at most one space."""
    return re.compile(rf"{_SP}?(?P<mark>{_any_mark(locale).pattern})(?![^\s.,;:!?)»\"'])")


def _number_kind(text: str) -> str:
    if "%" in text:
        return "percent"
    rest = "".join(ch for ch in text if not (ch.isdigit() or ch in _SIGNS + _SPACES + ".,%"))
    return "currency" if rest else "plain"


def _signed(text: str) -> bool:
    return any(ch in _SIGNS for ch in text.strip()[:4]) and not text.strip()[0].isdigit()


def _display_number(text: str, locale: str) -> _Number | None:
    try:
        value = parse_number(text, locale)
    except ValueError:
        return None
    if value is None:
        return None
    return _Number(value, _number_kind(text), _signed(text))


@cache
def _core_pattern(locale: str) -> re.Pattern[str]:
    loc = Locale.parse(locale.replace("-", "_"))
    group = babel_numbers.get_group_symbol(loc)
    decimal = re.escape(babel_numbers.get_decimal_symbol(loc))
    group_class = f"[{_SPACES}]" if group.isspace() else re.escape(group)
    return re.compile(
        rf"(?<![\d.,])(\d{{1,3}}(?:{group_class}\d{{3}})+(?:{decimal}\d+)?|\d+(?:{decimal}\d+)?)"
    )


def _currency_kind(mark: str, locale: str, currency: str) -> str:
    """currency for the business currency's own symbol or code, else other_currency."""
    return "currency" if _norm(mark) in _own_marks(locale, currency) else "other_currency"


def _left(before: str, locale: str) -> tuple[str, str, str]:
    """The text glued before a number, its sign and its prefix (a currency mark or other)."""
    left = re.search(r"(\S{0,6})$", before)
    chunk = left.group(1) if left else ""
    if _has(chunk, str.isdigit):
        chunk = ""  # a range such as "10-20": no sign or currency on the second number
    chunk = chunk.lstrip("([\"'«")
    sign = chunk[:1] if chunk[:1] in _SIGNS else ""
    prefix = chunk[1:] if sign else chunk
    if prefix and prefix[-1:] in _SIGNS:  # "$-3.10"
        sign, prefix = prefix[-1], prefix[:-1]
    if not prefix:
        # "FCFA 185,445.03", "-F CFA 1.00", "€ 5.00", "FCFA -5.00": a mark across one space
        # (any currency's, so another currency's is refused; review L1). Bounded tail.
        rest = before[: len(before) - len(chunk)] if chunk else before
        spaced = _mark_before(locale).search(rest[-32:])
        if spaced:
            sign, prefix = sign or spaced["sign"], spaced["mark"]
    return chunk, sign, prefix


def _right(after: str, locale: str) -> tuple[str, bool]:
    """What follows a number: a currency mark (inner spaces included) or a short word."""
    marked = _mark_after(locale).match(after)
    if marked:
        return marked["mark"], True
    right = re.match(rf"[{_SPACES}]?(\S{{1,6}})", after)
    return (right.group(1).rstrip(".,;:!?)»\"'") if right else ""), False


def _kind(prefix: str, suffix: str, marked: bool, locale: str, currency: str) -> str | None:
    """plain, percent, currency or other_currency; None for a number glued to other text."""
    if suffix.startswith("%"):
        return "percent"
    if prefix:
        if not (_mark(prefix, locale) or prefix[-1] in _CURRENCY_CHARS):
            return None
        kind = _currency_kind(prefix, locale, currency)
        if marked and kind == "currency":  # "$1,234.50 USD": both marks must be its own (M3)
            return _currency_kind(suffix, locale, currency)
        return kind
    if marked or suffix[:1] in _CURRENCY_CHARS:
        return _currency_kind(suffix, locale, currency)
    return "plain"


def _token(
    text: str, start: int, end: int, locale: str, currency: str
) -> tuple[_Number | None, str]:
    """The number at text[start:end] with its sign and type from the characters around it.

    Kind "other_currency" is an amount written with another currency's mark.
    """
    core = text[start:end]
    after = text[end:]
    if re.match(r"[.,]\d", after) or re.match(r"\d", after):
        return None, core + after[:3]  # "1,23" in en-CA, "1.234,50": another locale's format
    chunk, sign, prefix = _left(text[:start], locale)
    suffix, marked = _right(after, locale)
    kind = _kind(prefix, suffix, marked, locale, currency)
    if kind is None:
        return None, chunk + core  # glued to other text, such as "x5"
    try:
        value = parse_number(core, locale)
    except ValueError:
        return None, core
    if value is None:
        return None, core
    if sign in "-−" and sign:
        value = -value
    shown = sign + prefix + core + (suffix if kind != "plain" and not prefix else "")
    return _Number(value, kind, bool(sign)), shown


# After a number: an amount, a ratio or a magnitude, never a count (a second line of
# defence behind the noun allow-list).
_AMOUNT_AFTER = re.compile(
    rf"(?:[\s\u00a0\u202f-]*%|{_S}?(?:per{_S}?cent|pour{_S}?cent|pourcents?|percent|"
    r"points?|pts|times|fois|hundreds?|thousands?|millions?|billions?|trillions?|"
    r"centaines?|cents?|mille|milliers?|milliards?|dollars?|euros?|francs?|pounds?|livres?|"
    r"yens?|pesos?|rupees?|roupies?|grand)(?!\w))",
    re.IGNORECASE,
)
