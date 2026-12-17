"""Shared text helpers of the grounding check: spaces, signs, ISO dates, masking."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_SIGNS = "+-−"
_SPACES = "\u00a0\u202f\u2009 "
_SP = f"[{_SPACES}]"


def _mask(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


_RANGE_BEFORE = re.compile(rf"\d{_SP}*[–—-]{_SP}*$")


def _mask_phrases(text: str, phrases: Iterable[str]) -> str:
    folded = text.casefold()
    for phrase in sorted(set(phrases), key=len, reverse=True):
        needle = phrase.casefold()
        start = folded.find(needle)
        while start != -1:
            end = start + len(needle)
            before = folded[start - 1] if start else " "
            after = folded[end] if end < len(folded) else " "
            # A shown date that ends a day range ("2–29 nov. 2026") is left to the date
            # check, which checks both days; masked alone it would leave "2–" behind.
            range_end = needle[:1].isdigit() and _RANGE_BEFORE.search(folded[:start])
            if not (before.isalnum() or after.isalnum() or range_end):
                text = _mask(text, start, end)
                folded = _mask(folded, start, end)
            start = folded.find(needle, start + 1)
    return text


_S = r"[\s\u00a0\u202f]+"

_SPACE_RUN = re.compile(r"[\s\u00a0\u202f\u2009]{2,}")
_COMBINING_AFTER = re.compile(r"[A-Za-z0-9][\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff]")


def _normal(text: str) -> str:
    """NFC (so a letter and its accent are one character) and each run of spaces as its first
    space: the checks read "one space" between a value and its mark, unit or amount word, and
    doubled no-break spaces must not get around them (security review L1)."""
    text = unicodedata.normalize("NFC", text)
    return _SPACE_RUN.sub(lambda m: m.group()[0], text)
