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
from collections.abc import Iterable, Iterator
from datetime import date
from functools import cache

from babel import dates as babel_dates
from babel import numbers as babel_numbers

from app.ai.context import explanation_payload
from app.ai.grounding.allowed import _CODE, _Allowed, _allowed, _iso
from app.ai.grounding.numbers import (
    _AMOUNT_AFTER,
    WORD_CODES,
    _core_pattern,
    _mark_after,
    _mark_before,
    _token,
)
from app.ai.grounding.numbers import _mark_codes as _mark_codes
from app.ai.grounding.report import GroundingReport, Problem
from app.ai.grounding.text import (
    _COMBINING_AFTER,
    _ISO_DATE,
    _S,
    _SPACES,
    _mask,
    _mask_phrases,
    _normal,
)
from app.schemas.analysis import PresentedResult

__all__ = ["GroundingReport", "Problem", "WORD_CODES", "check_grounding", "loggable_words"]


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


_CONTEXT = 64  # characters read around a number: every wording below is shorter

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


_BARE_DECIMAL = re.compile(r"(?<![\d\w])[.,]\d+")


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
