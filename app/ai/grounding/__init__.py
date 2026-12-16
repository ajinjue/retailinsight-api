"""The grounding check (FR-16): every number in an AI answer must come from the result.

The answer's headline, details and caveats (already sanitised, so this checks what the user
will see) are compared with the display strings the explanation call was shown
(app/ai/context.explanation_payload), read with the business locale (format.parse_number).
A text passes only if every number in it is accounted for:

1. Display strings that contain letters and digits (product names such as "USB-C Cable 2m",
   formatted dates, periods) are found verbatim and set aside. A name made only of digits
   gets no free pass: it is a number like any other.
2. Dates written another way ("October 1 to 31, 2026", "31 oct. 2026", "2026-10-31") must be
   dates the result names; a month with a year must fall in a period of the result; a
   quarter ("Q3 2026", "T3 2026") likewise.
3. Ranks ("#1", "3rd", "1er", "2e") must be within the rows of the result (or its n).
4. Number words (two to twenty, tens, "deux" to "vingt") must describe the result's
   structure: its row or group counts, n, the two periods of a comparison, the number of
   filters, the length of a preset ("last 30 days"). Magnitude and ratio words ("million",
   "doubled", "twice", "deux fois") fail: they imply a number the tools did not compute.
   Three structural counts pass in their own wording only, as words or digits (_counts):
   for top_bottom_n, the groups not shown ("the remaining three categories", "the other
   three categories are not shown", "les trois catégories restantes"), the rows after the
   first ("the other four categories" exactly, "the next N" / "les N suivantes" for any N up
   to the rows shown minus 1); and the calendar months of a whole-month period, as covered
   by the data ("18 months", "dix-huit mois"; not when the list itself ranks months). The
   counted thing must be an allow-listed noun or the grouping dimension's own word, or the
   clause must end. A number written as an amount (sign, decimals, currency, %, glued to
   letters, a range, or followed by "percent", "times", "million" and the like) never gets
   these exemptions.
   For top_bottom_n, "N months" with another N (or a period that is not whole months) and
   "the next N" beyond the rows shown fail; any other mismatch is checked as before.
5. Every other number must equal a display value of the same type: a currency amount a
   currency display, a percentage a percentage, a plain number a count or plain number;
   with the same sign as displayed (a change shown "+25.0%" must be written "+25.0%").
   A currency amount must carry the business currency's own symbol (as the locale writes
   it) or ISO code, glued or across one ordinary, no-break or narrow no-break space
   ("FCFA 185,445.03", "F CFA 1.00", "1 234,50 $ US"); another currency's mark fails. An
   ISO code that is also an ordinary word (WORD_CODES: "top", "all", "sur") is a currency
   only in capitals, so "the 5 top categories" is a plain 5.
   Rounding, abbreviations ("1.2M", "5k", "3x"), other locales' formats ("1.234,50" in
   en-CA), non-ASCII digits and numbers glued to letters fail. A four-digit year passes when
   it is a year of the result's dates.

6. Three narrow wordings (TD-058, owner decision 2026-12-16), in English and French:
   "close to zero" / "near zero" / "proche de zéro" / "près de zéro" only for
   correlation_check when the shown coefficient is below NEAR_ZERO_BELOW (0.10) in absolute
   value, right after "correlation"/"coefficient" (optionally "of" and exactly the shown
   coefficient: "a coefficient of 0.09 is close to zero"); negated, "far from zero" or
   followed by an amount or unit word it always fails.
   "the two" / "these two" / "ces deux" + columns, measures, variables or values only for
   correlation_check, + periods only for compare_periods. A code ("P1060") or ISO date
   ("2025-06-01") only exactly as a whole value of a shown result row (or a code-shaped
   label), next to spaces or punctuation, never beside a currency mark, sign, %, amount or
   unit word, and never with a money or period prefix ("US500", "RS500", "FY2027",
   "Q32026" keep failing as glued text).

Known gaps (docs/tech-debt.md): wording that contradicts a correct number ("rose -5.2%"),
and a valid year written as a quantity ("2026 units").
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import cache
from typing import Any

from babel import Locale
from babel import dates as babel_dates
from babel import numbers as babel_numbers

from app.ai.context import LLM_RESULT_ROWS, explanation_payload
from app.presentation.format import DASH, parse_number
from app.schemas.analysis import PresentedResult

_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_SIGNS = "+-−"
_SPACES = "\u00a0\u202f\u2009 "
_SP = f"[{_SPACES}]"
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

_EN_WORDS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90, "dozen": 12,
}  # fmt: skip
# "neuf" (nine, but also "new") and "un/une" are left out: too common in ordinary French.
_FR_WORDS = {
    "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "dix": 10,
    "onze": 11, "douze": 12, "treize": 13, "quatorze": 14, "quinze": 15, "seize": 16,
    "vingt": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60,
    "douzaine": 12, "huit": 8, "zéro": 0,
}  # fmt: skip
_NUMBER_WORDS = {**_EN_WORDS, **_FR_WORDS, "zero": 0}
# Only as the second part of a compound ("twenty-one", "vingt-neuf"): alone they are too
# common ("one of", "un magasin", "neuf" meaning new).
_TAIL_ONLY = {"one": 1, "un": 1, "neuf": 9}
_SEPARATOR = "[\\s  ‐-―-]"
_EIGHTY = re.compile(rf"(?<!\w)quatre{_SEPARATOR}vingts?(?!\w)", re.IGNORECASE)
_WORD = re.compile(
    "(?<!\\w)("
    + "|".join(sorted([*_NUMBER_WORDS, *_TAIL_ONLY], key=len, reverse=True))
    + ")(?!\\w)",
    re.IGNORECASE,
)
_JOIN = re.compile(rf"{_SEPARATOR}{{1,8}}(?:et{_SEPARATOR}{{1,8}})?")
_TENS = frozenset({20, 30, 40, 50, 60, 70, 80, 90})


def _value(word: str) -> int:
    folded = word.casefold()
    return _NUMBER_WORDS.get(folded, _TAIL_ONLY.get(folded, 0))


def _compound(head: int, tail: int) -> int | None:
    """head and tail as one number ("twenty-five", "dix-sept", "soixante-et-onze")."""
    if head in _TENS and 1 <= tail <= 9 or head == 10 and 7 <= tail <= 9:
        return head + tail
    if head in (60, 80) and 10 <= tail <= 19:
        return head + tail
    return None


def _number_words(text: str) -> Iterator[tuple[int, str]]:
    """Each number named in words, compounds as one: (value, the words as written)."""
    for value, start, end in _number_word_spans(text):
        yield value, text[start:end]


def _number_word_spans(text: str) -> Iterator[tuple[int, int, int]]:
    """Each number named in words, compounds as one: (value, start, end)."""
    eighties = {m.start(): m.end() for m in _EIGHTY.finditer(text)}
    text = _EIGHTY.sub(lambda m: "eighty" + " " * (len(m.group()) - 6), text)
    found = list(_WORD.finditer(text))

    def end_of(word: re.Match[str]) -> int:
        """The end in the original text ("quatre-vingts" is read as "eighty")."""
        return eighties.get(word.start(), word.end())

    i = 0
    while i < len(found):
        word = found[i]
        value = _value(word[1])
        if i + 1 < len(found):
            following = found[i + 1]
            joined = _JOIN.fullmatch(text[end_of(word) : following.start()])
            total = _compound(value, _value(following[1])) if joined else None
            if total is not None:
                yield total, word.start(), end_of(following)
                i += 2
                continue
        if word[1].casefold() not in _TAIL_ONLY:
            yield value, word.start(), end_of(word)
        i += 1


# Words that state a quantity or ratio the tools did not compute.
_UNGROUNDED_WORDS = re.compile(
    r"(?<!\w)(hundreds?|thousands?|millions?|billions?|trillions?|twice|thrice|doubled|"
    r"doubling|tripled|tripling|quadrupled|halved|cent|cents|milles?|milliards?|"
    r"doublée?s?|triplée?s?|deux fois|trois fois)(?!\w)",
    re.IGNORECASE,
)
_BOTH = re.compile(r"(?<!\w)(?:les|tous|toutes|des)\s+$", re.IGNORECASE)
_RANK = re.compile(
    r"(?:(?<![\w#])#\s?(\d{1,4})(?!\d))|(?:(?<![\w.,])(\d{1,4})(st|nd|rd|th|er|re|ère|ème|eme|e)(?!\w))",
    re.IGNORECASE,
)
_QUARTER = re.compile(r"(?<!\w)([QT])([1-4])(?:\s+(\d{4}))?(?!\w)")
_GLUED = re.compile(r"\d[A-Za-zÀ-ɏ]|[A-Za-zÀ-ɏ]\d")

# ----- TD-058: three narrow wordings (owner decision, 2026-12-16) -----
# A product-style code: 1-4 ASCII letters, an optional - or _, then 2-12 digits ("P1060",
# "SKU-0042"). It passes only exactly as a shown label or row value (_mask_tokens).
_CODE = re.compile(r"(?P<prefix>[A-Za-z]{1,4})[-_]?\d{2,12}")
# Prefixes that make a code read as money or as a period: never masked, so such a value
# keeps failing as glued text ("US500", "RS500", "FY2027", "Q32026", "CAD100").
_MONEY_PREFIXES = frozenset(
    {"us", "ca", "c", "a", "au", "nz", "hk", "s", "r", "rs", "kr", "fr", "rp", "rm", "zl"}
)
_PERIOD_PREFIXES = frozenset({"fy", "cy", "q", "t", "h", "w", "wk"})
# Not part of a token on either side: letters, digits, _, hyphens, signs, currency marks, #
# and % (so "-P1060", "+P1060", "$P1060", "P1060%" and "P1060-B" never match).
_EDGE_CHARS = "\\w\\-+−±#%$€£¥¤₹₩₽"
# Unit words that turn a value into a quantity (beside the amount words of _AMOUNT_AFTER).
_UNIT_AFTER = re.compile(
    r"[\s\u00a0\u202f]*(?:units?|unités?|pcs|pieces?|pièces?|items?|kg|lbs?|bps|pp)(?!\w)",
    re.IGNORECASE,
)
# A currency symbol just before (any spacing), also glued to punctuation ("Total:$ P1060").
_SYMBOL_BEFORE = re.compile(r"[$€£¥¤₹₩₽][\s\u00a0\u202f]*$")
# "close to zero" for a correlation coefficient. Threshold: |r| < 0.10 as shown (2 decimals),
# the conventional bound of a negligible correlation; 0.10 and above fail.
NEAR_ZERO_BELOW = Decimal("0.10")
_NEAR_ZERO = re.compile(
    r"(?<!\w)(?:close\s+to|near|proche\s+de|près\s+de)[\s\u00a0\u202f]+(?:zero|zéro)(?!\w)",
    re.IGNORECASE,
)
_FAR_FROM_ZERO = re.compile(
    r"(?<!\w)(?:far\s+from|loin\s+de)[\s\u00a0\u202f]+(?:zero|zéro)(?!\w)", re.IGNORECASE
)
# The phrase must describe the coefficient: right after the correlation or the coefficient as
# the subject (optionally "of" and the shown coefficient), an optional verb and an optional
# degree word (an allow-list, security review L2: "nowhere near zero", "anything but close
# to zero", "the p-value is close to zero" and "a p-value of 0.09 is close to zero" fail).
_NEAR_ZERO_SUBJECT = re.compile(
    r"(?<!\w)(?:correlation|coefficient|corrélation)"
    # "of <number>" / "de <number>" / "d'un <number>": only the shown coefficient,
    # exactly as shown, sign included (checked in _wordings; owner, from S24's draft).
    r"(?:[\s\u00a0\u202f]+(?:of|de|d['’]un)[\s\u00a0\u202f]+(?P<number>[-+]?\d+(?:[.,]\d+)?))?"
    r"(?:[\s\u00a0\u202f]+(?:is|remains|stays|seems|appears|est|reste|demeure|semble))?"
    r"(?:[\s\u00a0\u202f]+(?:very|quite|really|fairly|extremely|très|assez|vraiment|plutôt))?"
    r"[\s\u00a0\u202f]+$",
    re.IGNORECASE,
)
# A negation shortly before the phrase also fails ("is not close to zero", "n'est pas").
_NEGATED = re.compile(
    r"(?:(?<!\w)(?:not|never|no\s+longer|nowhere|hardly|barely|but|pas|jamais|plus|guère)"
    r"|n't)(?:[\s\u00a0\u202f,]+[^\W\d_]+){0,6}[\s\u00a0\u202f,]+$",
    re.IGNORECASE,
)
# "the two columns" (correlation_check) and "the two periods" (compare_periods).
_THE_TWO = re.compile(
    r"(?<!\w)(?:the|these|ces)[\s\u00a0\u202f]+(?:two|deux)[\s\u00a0\u202f]+"
    r"(?P<noun>columns|measures|variables|values|periods|colonnes|mesures|valeurs|périodes)"
    r"(?!\w)",
    re.IGNORECASE,
)
_PAIR_OF = {
    "columns": "columns", "measures": "columns", "variables": "columns", "values": "columns",
    "colonnes": "columns", "mesures": "columns", "valeurs": "columns", "periods": "periods",
    "périodes": "periods",
}  # fmt: skip


@dataclass(frozen=True)
class Problem:
    kind: str
    text: str


@dataclass(frozen=True)
class GroundingReport:
    problems: tuple[Problem, ...]

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class _Number:
    value: Decimal
    kind: str  # "currency", "percent" or "plain"
    signed: bool  # written with an explicit + or -


@dataclass
class _Allowed:
    numbers: set[_Number] = field(default_factory=set)
    phrases: list[str] = field(default_factory=list)
    dates: set[date] = field(default_factory=set)
    months: set[tuple[int, int]] = field(default_factory=set)
    structural: set[int] = field(default_factory=set)
    max_rank: int = 0
    # The three counts allowed only in their own wording (_counts); None when not applicable.
    top_bottom: bool = False
    rest: int | None = None  # top_bottom_n: groups not shown
    after_first: int | None = None  # top_bottom_n: rows shown after the first
    whole_months: int | None = None  # calendar months of a whole-month period
    count_nouns: frozenset[str] = frozenset()  # what a count may count (_COUNT_NOUNS)
    # TD-058: exact codes and ISO dates shown in the result (_mask_tokens), whether "close to
    # zero" describes the shown correlation, and what "the two ..." may name (_wordings).
    tokens: set[str] = field(default_factory=set)
    near_zero: bool = False
    coefficient: str | None = None  # the shown coefficient ("0.09", "0,09", "-0.05")
    pairs: frozenset[str] = frozenset()  # "columns" (correlation_check), "periods" (compare)

    @property
    def years(self) -> set[int]:
        return {year for year, _ in self.months}


# ----- reading numbers -----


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


# ----- what the result allows -----


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _raw_dates(value: Any) -> Iterator[date]:
    if isinstance(value, date | datetime):
        yield value.date() if isinstance(value, datetime) else value
    elif isinstance(value, str):
        found = _ISO_DATE.match(value)
        if found:
            try:
                yield date(int(found[1]), int(found[2]), int(found[3]))
            except ValueError:
                return
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _raw_dates(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _raw_dates(item)


def _months_between(start: date, end: date) -> Iterator[tuple[int, int]]:
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        yield year, month
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _add_range(allowed: _Allowed, start: date | None, end: date | None) -> None:
    if start is None or end is None:
        return
    allowed.dates.update({start, end})
    allowed.months.update(_months_between(min(start, end), max(start, end)))


def _ints(text: str, locale: str) -> Iterable[int]:
    number = _display_number(text, locale)
    if number is not None and number.value == number.value.to_integral_value():
        yield int(number.value)


def _trusted(allowed: _Allowed, text: str, locale: str) -> None:
    """A string the presentation layer formatted from a number or date: any type allowed."""
    number = _display_number(text, locale)
    if number is not None:
        allowed.numbers.add(number)
        if number.value == 0:
            allowed.structural.add(0)  # "zero duplicate rows" when 0 is shown
    elif _has(text, str.isdigit) and _has(text, str.isalpha):
        allowed.phrases.append(text)


def _label(allowed: _Allowed, text: str, locale: str) -> None:
    """Text from the data or the model (category keys, column names, filter values).

    It may be repeated verbatim, and a label that is a plain number ("1001") allows that
    plain number, but it never allows a currency amount, a percentage or a date: a category
    named "$1,250,000.00" or "2019-01-01 promo" must not ground an invented total or month.
    """
    if _CODE.fullmatch(text):
        allowed.tokens.add(text)  # a code-shaped label: masked only in safe context (TD-058)
    elif _has(text, str.isdigit) and _has(text, str.isalpha):
        allowed.phrases.append(text)
    number = _display_number(text, locale)
    if number is not None:
        allowed.numbers.add(_Number(number.value, "plain", False))


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float | Decimal) and not isinstance(value, bool)


def _shown(allowed: _Allowed, raw: Any, shown: str, locale: str) -> None:
    """A display string and the raw value it came from: trusted only if formatted from a
    number, or from a date (an ISO value shown as a medium date)."""
    if _is_number(raw):
        _trusted(allowed, shown, locale)
    elif isinstance(raw, str) and _ISO_DATE.match(raw) and shown != raw:
        _trusted(allowed, shown, locale)
        allowed.dates.update(_raw_dates(raw))
        for day in _raw_dates(raw):
            _add_range(allowed, day, day)
    elif shown != DASH:
        _label(allowed, shown, locale)


def _atoms(allowed: _Allowed, raw: Any, cell: str) -> None:
    """Codes and ISO dates that are a whole value of a shown cell (the cell itself, or one
    element of a list cell such as duplicate_report's example values) and appear verbatim in
    the cell the model saw (TD-058). A code or date inside a longer label gives nothing."""
    values = raw if isinstance(raw, list) else [raw]
    # The elements the cell shows (format.py joins a list with ", "): an exact element, never
    # a substring, so a value cut from the cell gives nothing (security review L3).
    shown = set(cell.split(", "))
    for value in values:
        if isinstance(value, str) and value in shown and (_CODE.fullmatch(value) or _iso(value)):
            allowed.tokens.add(value)


def _iso(text: str) -> bool:
    """A valid calendar date written exactly YYYY-MM-DD."""
    if not _ISO_DATE.fullmatch(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _raw_at(data: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(data, Mapping):
            return None
        data = data.get(part)
    return data


def _raw_rows(data: Any) -> list[Any]:
    """The data rows the display table was built from (format.py's table order)."""
    if isinstance(data, Mapping):
        for name in ("rows", "flagged", "columns", "examples"):
            rows = data.get(name)
            if isinstance(rows, list) and all(isinstance(r, Mapping) for r in rows):
                return rows
    return []


def _allow_display(allowed: _Allowed, result: PresentedResult) -> None:
    """Display values and table cells, trusted by the raw value they were formatted from."""
    display = result.display
    locale = display.locale
    for path, shown in display.values.items():
        _shown(allowed, _raw_at(result.data, path), shown, locale)
    if display.table is None:
        return
    rows = _raw_rows(result.data)
    for i, cells in enumerate(display.table.rows[:LLM_RESULT_ROWS]):
        raw_row = rows[i] if i < len(rows) else {}
        for column, cell in zip(display.table.columns, cells, strict=True):
            _shown(allowed, raw_row.get(column), cell, locale)
            _atoms(allowed, raw_row.get(column), cell)
    for column in display.table.columns:
        _label(allowed, column, locale)


def _allow_values(allowed: _Allowed, result: PresentedResult, payload: Mapping[str, Any]) -> None:
    """Display numbers and dates (trusted by where they came from), and labels."""
    locale = result.display.locale
    _allow_display(allowed, result)
    # Strings the explanation payload formats itself (counts, periods, the anchor date).
    table = payload.get("table") or {}
    own = [payload.get("rows_used"), payload.get("period"), payload.get("anchor_date")]
    own += [table.get("rows_shown"), table.get("rows_in_result")]
    for warning in payload.get("warnings", []):
        own += [warning.get("count"), warning.get("period")]
        if warning.get("column"):
            _label(allowed, str(warning["column"]), locale)
    for text in own:
        if isinstance(text, str):
            _trusted(allowed, text, locale)
    for value in (payload.get("grouping") or {}).values():
        if isinstance(value, str):
            _label(allowed, value, locale)
    metric = payload.get("metric") or {}
    if metric.get("column"):
        _label(allowed, str(metric["column"]), locale)
    _allow_filters(allowed, result)


def _allow_filters(allowed: _Allowed, result: PresentedResult) -> None:
    """Filter columns and values the routing call chose: labels, or plain numbers."""
    locale = result.display.locale
    for f in result.filters:
        _label(allowed, f.column, locale)
        for v in f.value if isinstance(f.value, list) else [f.value]:
            if _is_number(v):
                allowed.numbers.add(_Number(Decimal(str(v)), "plain", False))
            elif isinstance(v, str):
                _label(allowed, v, locale)


def _allow_dates(allowed: _Allowed, result: PresentedResult) -> None:
    """Dates the result shows, and the months its periods cover (the data's full coverage is
    not shown to the explanation call, so it allows nothing)."""
    resolved = result.date_range
    if resolved is not None:
        _add_range(allowed, resolved.start, resolved.end)
        _add_range(allowed, resolved.period_start, resolved.period_end)
        allowed.dates.add(resolved.anchor_date)
    for warning in result.warnings:
        _add_range(allowed, warning.start, warning.end)
    if resolved is not None and not resolved.empty:
        # The dates the result covers (clipped to the data), not the period asked for.
        allowed.whole_months = _whole_months(resolved.start, resolved.end)
    period_b = (result.grouping or {}).get("period_b")
    if isinstance(period_b, Mapping):
        _add_range(allowed, *(next(_raw_dates(period_b.get(k)), None) for k in ("start", "end")))
    # Dates inside the data (period keys, date metrics) are allowed by _allow_values, and
    # only when they were shown as dates: a text value that starts with a date is a label.


def _whole_months(start: date, end: date) -> int | None:
    """The calendar months from start to end when both ends are whole months, else None."""
    if start.day != 1 or start > end or (end + timedelta(days=1)).day != 1:
        return None
    return (end.year - start.year) * 12 + end.month - start.month + 1


def _preset_days(result: PresentedResult) -> list[int]:
    resolved = result.date_range
    if resolved is None or resolved.preset not in ("last_7_days", "last_30_days", "last_n_days"):
        return []
    return [(resolved.period_end - resolved.period_start).days + 1]


def _allow_structure(
    allowed: _Allowed, result: PresentedResult, payload: Mapping[str, Any]
) -> None:
    """Row and group counts, n, the two periods, filters and preset lengths (number words,
    ranks and small counts may describe them)."""
    locale = result.display.locale
    table = payload.get("table") or {}
    sizes = [
        n
        for key in ("rows_shown", "rows_in_result")
        for n in _ints(str(table.get(key, "")), locale)
    ]
    for key in ("groups", "values_checked", "rows", "columns_with_missing"):
        sizes.extend(_ints(str(payload["values"].get(key, "")), locale))
    n = (result.grouping or {}).get("n")
    if isinstance(n, int):
        sizes.append(n)
    allowed.max_rank = max([*sizes, 0])
    allowed.structural.update(
        sizes, _preset_days(result), [len(result.filters)] if result.filters else []
    )
    if any(w.code == "zero_base" for w in result.warnings):
        allowed.structural.add(0)  # "a base of zero"
    if result.tool_name == "compare_periods":
        allowed.structural.add(2)
        allowed.pairs = frozenset({"periods"})
    if result.tool_name == "correlation_check":
        grouping = result.grouping or {}
        if grouping.get("x") and grouping.get("y") and grouping["x"] != grouping["y"]:
            allowed.pairs = frozenset({"columns"})
        shown_coefficient = str(payload["values"].get("coefficient", DASH))
        coefficient = _display_number(shown_coefficient, locale)
        allowed.near_zero = coefficient is not None and abs(coefficient.value) < NEAR_ZERO_BELOW
        allowed.coefficient = shown_coefficient if coefficient is not None else None
    if result.tool_name == "top_bottom_n":
        shown = next(iter(_ints(str(table.get("rows_shown", "")), locale)), 0)
        groups = next(iter(_ints(str(payload["values"].get("groups", "")), locale)), 0)
        allowed.top_bottom = True
        allowed.count_nouns = _COUNT_NOUNS | _dimension_nouns(result)
        allowed.after_first = shown - 1 if shown >= 2 else None
        allowed.rest = groups - shown if shown and groups > shown else None
    allowed.numbers.update(_Number(Decimal(v), "plain", False) for v in allowed.structural)


def _dimension_nouns(result: PresentedResult) -> frozenset[str]:
    """The grouping dimension's words and their plurals ("store_location": "store",
    "stores", "location", "locations"), so "the next 3 store locations" counts."""
    dimension = (result.grouping or {}).get("dimension")
    words: set[str] = set()
    for word in re.findall(r"[^\W\d_]{2,30}", str(dimension or "").casefold())[:4]:
        words.update({word, word + "s", word + "es"})
        if word.endswith("y"):
            words.add(word[:-1] + "ies")
    return frozenset(words)


def _allowed(result: PresentedResult, payload: Mapping[str, Any]) -> _Allowed:
    allowed = _Allowed()
    _allow_values(allowed, result, payload)
    _allow_dates(allowed, result)
    _allow_structure(allowed, result, payload)
    return allowed


# ----- checking a text -----


@cache
def _month_names() -> dict[str, int]:
    names: dict[str, int] = {}
    for loc in ("en_CA", "en_GB", "en_US", "fr_CA"):
        for width in ("wide", "abbreviated"):
            for context in ("format", "stand-alone"):
                for month, name in babel_dates.get_month_names(width, context, loc).items():
                    names[name.casefold().rstrip(".")] = month
    names["sept"] = 9
    return names


@cache
def _date_patterns() -> tuple[re.Pattern[str], ...]:
    month = (
        "(?P<m>"
        + "|".join(re.escape(n) for n in sorted(_month_names(), key=len, reverse=True))
        + r")\.?"
    )
    dash = rf"[{_SPACES}]*(?:[–—-]|to|au|à)[{_SPACES}]*"
    sp = f"[{_SPACES}]+"
    day = r"(?P<d1>\d{1,2})(?:er|re|st|nd|rd|th)?"
    day2 = r"(?P<d2>\d{1,2})"
    year = r"(?P<y>\d{4})"
    flags = re.IGNORECASE
    return (
        # "October 1–31, 2026", "Oct 1, 2026", "October 31"
        re.compile(rf"(?<!\w){month}{sp}{day}(?:{dash}{day2})?(?:,?{sp}{year})?(?!\d)", flags),
        # "1–31 oct. 2026", "31 octobre 2026", "1er mars"
        re.compile(rf"(?<![\w.,]){day}(?:{dash}{day2})?{sp}{month}(?:{sp}{year})?(?!\d)", flags),
        # "October 2026", "oct. 2026"
        re.compile(rf"(?<!\w){month}{sp}{year}(?!\d)", flags),
    )


def _mask(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def _mask_phrases(text: str, phrases: Iterable[str]) -> str:
    folded = text.casefold()
    for phrase in sorted(set(phrases), key=len, reverse=True):
        needle = phrase.casefold()
        start = folded.find(needle)
        while start != -1:
            end = start + len(needle)
            before = folded[start - 1] if start else " "
            after = folded[end] if end < len(folded) else " "
            if not (before.isalnum() or after.isalnum()):
                text = _mask(text, start, end)
                folded = _mask(folded, start, end)
            start = folded.find(needle, start + 1)
    return text


def _check_date(found: re.Match[str], allowed: _Allowed) -> bool:
    parts = found.groupdict()
    month = _month_names()[parts["m"].casefold().rstrip(".")]
    year = int(parts["y"]) if parts.get("y") else None
    days = [int(parts[k]) for k in ("d1", "d2") if parts.get(k)]
    if not days:
        return year is not None and (year, month) in allowed.months
    for day in days:
        matches = [
            d for d in allowed.dates if (d.month, d.day) == (month, day) and year in (None, d.year)
        ]
        if not matches:
            return False
    return True


def _dates(text: str, allowed: _Allowed, problems: list[Problem]) -> str:
    for found in list(_ISO_DATE.finditer(text)):
        try:
            day = date(int(found[1]), int(found[2]), int(found[3]))
        except ValueError:
            day = None
        if day not in allowed.dates:
            problems.append(Problem("date", found.group()))
        text = _mask(text, found.start(), found.end())
    for pattern in _date_patterns():
        for found in list(pattern.finditer(text)):
            if not _check_date(found, allowed):
                problems.append(Problem("date", found.group()))
            text = _mask(text, found.start(), found.end())
    for found in list(_QUARTER.finditer(text)):
        quarter = int(found[2])
        year = int(found[3]) if found[3] else None
        months = {3 * (quarter - 1) + i for i in (1, 2, 3)}
        if not any(m in months and year in (None, y) for y, m in allowed.months):
            problems.append(Problem("quarter", found.group()))
        text = _mask(text, found.start(), found.end())
    return text


def _ranks(text: str, allowed: _Allowed, problems: list[Problem]) -> str:
    for found in list(_RANK.finditer(text)):
        rank = int(found[1] or found[2])
        if not 1 <= rank <= max(allowed.max_rank, 1):
            problems.append(Problem("rank", found.group()))
        text = _mask(text, found.start(), found.end())
    return text


# ----- TD-058: codes, ISO dates, "close to zero", "the two ..." -----


def _token_allowed(token: str) -> bool:
    """A shown code or ISO date that may be repeated: never a money or period look-alike."""
    code = _CODE.fullmatch(token)
    if code is None:
        return _iso(token)
    prefix = code["prefix"].casefold()
    if prefix in _MONEY_PREFIXES or prefix in _PERIOD_PREFIXES:
        return False
    return prefix.upper() not in _iso_currency_codes()


@cache
def _iso_currency_codes() -> frozenset[str]:
    return frozenset(babel_numbers.list_currencies())


def _as_amount(before: str, after: str, locale: str) -> bool:
    """A value written as money, a share or a quantity: a currency mark across one space (or a
    currency symbol across any spacing), an amount or unit word, or % after it."""
    if _mark_before(locale).search(before[-32:]) or _mark_after(locale).match(after):
        return True
    if _SYMBOL_BEFORE.search(before[-32:]):
        return True
    return bool(_AMOUNT_AFTER.match(after) or _UNIT_AFTER.match(after))


def _mask_tokens(text: str, allowed: _Allowed, locale: str) -> str:
    """Codes and ISO dates the result shows, repeated exactly (case-sensitive), next to
    punctuation or spaces only, and never as an amount (TD-058). Anything else is left for
    the checks below (glued text, dates), so it fails as before."""
    for token in sorted(allowed.tokens, key=len, reverse=True):
        if not _token_allowed(token):
            continue
        # Never right after or before a decimal part ("1.P1060", "P1060.5", "P1060,50"):
        # security review M1.
        pattern = re.compile(
            rf"(?<![{_EDGE_CHARS}])(?<!\d[.,]){re.escape(token)}(?![{_EDGE_CHARS}])(?![.,]\d)"
        )
        for found in list(pattern.finditer(text)):
            if not _as_amount(text[: found.start()], text[found.end() :], locale):
                text = _mask(text, found.start(), found.end())
    return text


def _wordings(text: str, allowed: _Allowed, problems: list[Problem]) -> str:
    """ "close to zero" for a small shown correlation and "the two columns|periods" where the
    tool compares two of them: masked when right; a near-zero phrase that is negated, carries
    a unit or amount, or does not fit the result always fails (TD-058)."""
    for found in list(_FAR_FROM_ZERO.finditer(text)):
        problems.append(Problem("near_zero", found.group()))
        text = _mask(text, found.start(), found.end())
    for found in list(_NEAR_ZERO.finditer(text)):
        before, after = text[: found.start()], text[found.end() :]
        window = before[-60:]
        subject = _NEAR_ZERO_SUBJECT.search(window)
        if subject is not None and subject["number"] is not None:
            # The number read as a word, so a negation before it is still seen ("never was a
            # correlation of 0.09 close to zero"): security review of the follow-up, L1.
            window = window[: subject.start("number")] + "x" + window[subject.end("number") :]
        ok = (
            allowed.near_zero
            and subject is not None
            # "a coefficient of 0.09": exactly the shown coefficient, sign included
            and subject["number"] in (None, allowed.coefficient)
            and not _NEGATED.search(window)
            and not (_AMOUNT_AFTER.match(after) or _UNIT_AFTER.match(after))
        )
        if not ok:
            problems.append(Problem("near_zero", found.group()))
        text = _mask(text, found.start(), found.end())
    for found in list(_THE_TWO.finditer(text)):
        if _PAIR_OF[found["noun"].casefold()] in allowed.pairs:
            text = _mask(text, found.start(), found.end())
    return text


# ----- the three counts allowed in their own wording -----

_S = r"[\s\u00a0\u202f]+"
_CONTEXT = 64  # characters read around a number: every wording below is shorter
# What a count may count (an allow-list, never a deny-list: "three-quarters", "3 years" or
# "2 bucks" must not pass). The grouping dimension's own words are added per result.
_COUNT_NOUNS = frozenset(
    {
        "category", "categories", "product", "products", "store", "stores", "item", "items",
        "group", "groups", "row", "rows", "one", "ones", "location", "locations", "brand",
        "brands", "region", "regions", "channel", "channels", "customer", "customers",
        "supplier", "suppliers", "catégorie", "catégories", "produit", "produits", "magasin",
        "magasins", "article", "articles", "groupe", "groupes", "ligne", "lignes", "marque",
        "marques", "région", "régions", "canal", "canaux", "emplacement", "emplacements",
        "client", "clients", "fournisseur", "fournisseurs",
    }
)  # fmt: skip
_REMAINING_BEFORE = re.compile(rf"(?<!\w)the{_S}remaining{_S}$", re.IGNORECASE)
_OTHER_BEFORE = re.compile(rf"(?<!\w)the{_S}other{_S}$", re.IGNORECASE)
_NEXT_BEFORE = re.compile(rf"(?<!\w)the{_S}next{_S}$", re.IGNORECASE)
_LES_BEFORE = re.compile(rf"(?<!\w)les{_S}$", re.IGNORECASE)
_WORD_AT = re.compile(rf"{_S}([^\W\d_]+)")
_END = re.compile(r"(?:[\s\u00a0\u202f]*(?:[.,;:!?)»\"']|$))")
_NOT_SHOWN = re.compile(
    rf"{_S}(?:are|were){_S}not{_S}(?:shown|listed|included|displayed)(?!\w)", re.IGNORECASE
)
_FR_NOT_SHOWN = re.compile(
    rf"{_S}ne{_S}(?:sont|figurent){_S}pas{_S}(?:affiché|montré|listé|inclus|présenté)\w*",
    re.IGNORECASE,
)
_RESTANT = re.compile(r"restant(?:e|s|es)?", re.IGNORECASE)
_SUIVANT = re.compile(r"suivant(?:e|s|es)?", re.IGNORECASE)
_MONTH_NOUNS = frozenset({"month", "months", "mois"})
_MONTHS_AFTER = re.compile(rf"{_S}(?:months|mois)(?!\w)", re.IGNORECASE)
_DIGIT_COUNT = re.compile(r"(?<![\d.,])\d{1,3}(?![\d\w])")
# After a number: an amount, a ratio or a magnitude, never a count (a second line of
# defence behind the noun allow-list).
_AMOUNT_AFTER = re.compile(
    rf"(?:[\s\u00a0\u202f-]*%|{_S}?(?:per{_S}?cent|pour{_S}?cent|pourcents?|percent|"
    r"points?|pts|times|fois|hundreds?|thousands?|millions?|billions?|trillions?|"
    r"centaines?|cents?|mille|milliers?|milliards?|dollars?|euros?|francs?|pounds?|livres?|"
    r"yens?|pesos?|rupees?|roupies?|grand)(?!\w))",
    re.IGNORECASE,
)


def _amount_like(before: str, after: str, locale: str) -> bool:
    """A number written as an amount, a ratio, glued to text, or part of a range or of a
    larger number (also across one space, as fr-CA groups thousands)."""
    if re.search(r"[\d.,+\-−–—/×*$€£¥¤₹₩₽][\s\u00a0\u202f]?$", before):
        return True  # a sign, range, currency symbol or another number just before
    if re.match(r"[\s\u00a0\u202f]?[.,]?\d|[^\W\d_]|-", after) or _AMOUNT_AFTER.match(after):
        return True  # more digits, a letter or hyphen glued on, or an amount word after
    # A currency code or symbol across one space.
    return bool(_mark_before(locale).search(before[-32:]) or _mark_after(locale).match(after))


def _nouns(after: str, nouns: frozenset[str], most: int = 2) -> int:
    """The length of the one or two counted nouns at the start of after (0 if none)."""
    end = 0
    for _ in range(most):
        word = _WORD_AT.match(after, end)
        if not word or word[1].casefold() not in nouns:
            break
        end = word.end()
    return end


def _english_wording(before: str, after: str, nouns: frozenset[str]) -> str | None:
    tail = after[_nouns(after, nouns) :]
    if _OTHER_BEFORE.search(before) and _NOT_SHOWN.match(tail):
        return "rest"
    if not _END.match(tail) and tail == after:  # neither a counted noun nor the end
        return None
    if _REMAINING_BEFORE.search(before):
        return "rest"
    if _OTHER_BEFORE.search(before):
        return "other"
    return "next" if _NEXT_BEFORE.search(before) else None


def _french_wording(before: str, after: str, nouns: frozenset[str]) -> str | None:
    """ "les N [autres] [catégories] restantes|suivantes", "les N autres [catégories] [ne sont
    pas affichées]"."""
    if not _LES_BEFORE.search(before):
        return None
    autres = re.match(rf"{_S}autres(?!\w)", after, re.IGNORECASE)
    rest = after[autres.end() :] if autres else after
    rest = rest[_nouns(rest, nouns) :]
    word = _WORD_AT.match(rest)
    if word and (_RESTANT.fullmatch(word[1]) or _SUIVANT.fullmatch(word[1])):
        if not _END.match(rest[word.end() :]) and not _WORD_AT.match(rest[word.end() :]):
            return None
        return "rest" if _RESTANT.fullmatch(word[1]) else "next"
    if autres and _FR_NOT_SHOWN.match(rest):
        return "rest"
    if autres and (_END.match(rest) or rest != after[autres.end() :]):
        return "other"
    return None


def _count_wording(before: str, after: str, top_bottom: bool, nouns: frozenset[str]) -> str | None:
    """Which of the three counts the words around a number describe, if any."""
    if _MONTHS_AFTER.match(after) and not nouns & _MONTH_NOUNS:
        return "months"  # unless the list itself ranks months ("the next 4 months")
    if not top_bottom:
        return None
    return _english_wording(before, after, nouns) or _french_wording(before, after, nouns)


def _count_ok(wording: str, value: int, allowed: _Allowed) -> bool:
    expected = {
        "months": allowed.whole_months,
        "rest": allowed.rest,
        "other": allowed.after_first,
    }
    if wording == "next":
        return allowed.after_first is not None and 1 <= value <= allowed.after_first
    return expected[wording] is not None and value == expected[wording]


def _count_rejected(wording: str, value: int, allowed: _Allowed) -> bool:
    """The two mismatches that fail outright (top_bottom_n only); others use the old checks."""
    if not allowed.top_bottom:
        return False
    if wording == "months":
        return True  # not the period's whole-month count, or not whole months
    return wording == "next" and value > (allowed.after_first or 0)


def _counts(text: str, allowed: _Allowed, locale: str, problems: list[Problem]) -> str:
    """The three structural counts in their own wording: masked when right (see the
    module docstring, item 4). The words around each number are read from the text as it
    was before this pass, at most _CONTEXT characters each way."""
    original = text
    candidates = [(v, s, e, "number_word") for v, s, e in _number_word_spans(text)]
    candidates += [(int(m[0]), m.start(), m.end(), "number") for m in _DIGIT_COUNT.finditer(text)]
    for value, start, end, kind in candidates:
        before = original[max(start - _CONTEXT, 0) : start]
        after = original[end : end + _CONTEXT]
        wording = _count_wording(before, after, allowed.top_bottom, allowed.count_nouns)
        if wording is None or _amount_like(before, after, locale):
            continue
        if _count_ok(wording, value, allowed):
            text = _mask(text, start, end)
        elif _count_rejected(wording, value, allowed):
            problems.append(Problem(kind, original[start:end]))
            text = _mask(text, start, end)
    return text


_LOGGABLE_WORDS = frozenset([*_NUMBER_WORDS, *_TAIL_ONLY, "et", "vingts"])


def loggable_words(problems: Iterable[Problem], limit: int = 5) -> list[str]:
    """Rejected number and quantity words that come from the fixed lists above (safe to
    log: never a label, a value or other draft text), lower case, at most limit."""
    words: list[str] = []
    for problem in problems:
        tokens = re.split(rf"{_SEPARATOR}+", problem.text.casefold())
        if problem.kind == "number_word" and all(t in _LOGGABLE_WORDS for t in tokens):
            word = "-".join(tokens)
        elif problem.kind == "quantity_word" and _UNGROUNDED_WORDS.fullmatch(problem.text):
            word = " ".join(tokens)
        else:
            continue
        if word not in words:
            words.append(word)
    return words[:limit]


def _words(text: str, allowed: _Allowed, problems: list[Problem]) -> None:
    for found in _UNGROUNDED_WORDS.finditer(text):
        problems.append(Problem("quantity_word", found.group()))
    # Number words describe the result's structure only (never an amount or percentage:
    # "forty percent" must not pass because some label or count is 40).
    for value, words in _number_words(text):
        if words.casefold() == "deux" and _BOTH.search(text[: text.find(words)]):
            continue  # "les deux", "tous les deux": both
        if value not in allowed.structural:
            problems.append(Problem("number_word", words))


def _numbers(
    text: str, allowed: _Allowed, locale: str, currency: str, problems: list[Problem]
) -> None:
    for found in _GLUED.finditer(text):
        problems.append(Problem("glued", text[max(found.start() - 3, 0) : found.end() + 3].strip()))
    # A decimal part with no digit before it (".5%", or digits left after a masked code or
    # date such as "P1060.5"): the number pattern below never starts there (review M1).
    for found in _BARE_DECIMAL.finditer(text):
        problems.append(Problem("format", found.group()))
    # Any numeral other than ASCII digits: other scripts' digits (Nd), letter numerals such
    # as Roman numeral characters (Nl), superscripts and fractions (No).
    if any(unicodedata.category(ch).startswith("N") and not "0" <= ch <= "9" for ch in text):
        problems.append(Problem("digits", "non-ASCII numeral"))
    for found in _core_pattern(locale).finditer(text):
        number, shown = _token(text, found.start(), found.end(), locale, currency)
        if number is None:
            problems.append(Problem("format", shown))
            continue
        if number.kind == "other_currency":
            problems.append(Problem("currency", shown))
            continue
        if number in allowed.numbers:
            continue
        is_year = (
            number.kind == "plain"
            and not number.signed
            and re.fullmatch(r"\d{4}", found.group())
            and int(found.group()) in allowed.years
        )
        if not is_year:
            problems.append(Problem("number", shown))


_SPACE_RUN = re.compile(r"[\s\u00a0\u202f\u2009]{2,}")
_COMBINING_AFTER = re.compile(r"[A-Za-z0-9][\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff]")
_BARE_DECIMAL = re.compile(r"(?<![\d\w])[.,]\d+")


def _normal(text: str) -> str:
    """NFC (so a letter and its accent are one character) and each run of spaces as its first
    space: the checks read "one space" between a value and its mark, unit or amount word, and
    doubled no-break spaces must not get around them (security review L1)."""
    text = unicodedata.normalize("NFC", text)
    return _SPACE_RUN.sub(lambda m: m.group()[0], text)


def check_grounding(texts: Iterable[str], result: PresentedResult) -> GroundingReport:
    """Every number in the texts accounted for by the result (see the module docstring)."""
    payload = explanation_payload(result)
    allowed = _allowed(result, payload)
    locale = result.display.locale
    problems: list[Problem] = []
    phrases = [_normal(p) for p in allowed.phrases]
    for original in texts:
        text = _normal(original.replace("−", "-"))
        if _COMBINING_AFTER.search(text):
            # A combining mark on an ASCII letter or digit (U+0301 after a code or after
            # zero) hides it from the patterns below: security review L1.
            problems.append(Problem("format", "combining mark"))
        text = _mask_phrases(text, phrases)
        text = _mask_tokens(text, allowed, locale)
        text = _wordings(text, allowed, problems)
        text = _dates(text, allowed, problems)
        text = _ranks(text, allowed, problems)
        text = _counts(text, allowed, locale, problems)
        _words(text, allowed, problems)
        _numbers(text, allowed, locale, result.display.currency, problems)
    return GroundingReport(tuple(problems))
