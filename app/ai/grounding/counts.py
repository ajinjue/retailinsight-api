"""The three structural counts allowed in their own wording (item 4 of the check)."""

from __future__ import annotations

import re

from app.ai.grounding.allowed import _Allowed
from app.ai.grounding.numbers import _AMOUNT_AFTER, _mark_after, _mark_before
from app.ai.grounding.report import Problem
from app.ai.grounding.text import _S, _mask
from app.ai.grounding.words import _number_word_spans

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
