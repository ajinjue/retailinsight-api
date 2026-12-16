"""The TD-058 wordings: shown codes and ISO dates, "close to zero", "the two ..." (item 6)."""

from __future__ import annotations

import re
from functools import cache

from babel import numbers as babel_numbers

from app.ai.grounding.allowed import _CODE, _Allowed, _iso
from app.ai.grounding.numbers import _AMOUNT_AFTER, _mark_after, _mark_before
from app.ai.grounding.report import Problem
from app.ai.grounding.text import _mask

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
