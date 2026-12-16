"""Dates, quarters and ranks (items 2 and 3 of the check)."""

from __future__ import annotations

import re
from datetime import date
from functools import cache

from babel import dates as babel_dates

from app.ai.grounding.allowed import _Allowed
from app.ai.grounding.report import Problem
from app.ai.grounding.text import _ISO_DATE, _SPACES, _mask

_RANK = re.compile(
    r"(?:(?<![\w#])#\s?(\d{1,4})(?!\d))|(?:(?<![\w.,])(\d{1,4})(st|nd|rd|th|er|re|ère|ème|eme|e)(?!\w))",
    re.IGNORECASE,
)
_QUARTER = re.compile(r"(?<!\w)([QT])([1-4])(?:\s+(\d{4}))?(?!\w)")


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
