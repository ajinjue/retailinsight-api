"""Relative periods are the real calendar (owner decision 2026-12-28, replacing D10 and D45 for
chat questions): this/last week, month, quarter and year, month/quarter/year to date, last N
days, today and yesterday, in English and French, in the business time zone.

Tools run with anchor="today" (app/ai/orchestrator.py). This module adds what the routed
periods alone cannot do, after routing, in code:

- the gate: the rules apply only when the question names a relative period and no explicit
  date, month, year or quarter; a follow-up naming no period follows the newest earlier user
  turn that named one, and one that follows a clicked button keeps the clicked dates (gate);
- each routed period is matched with the real calendar's named periods (named_periods);
- a comparison of two relative periods: "this X" against "last X" compares the same days
  (this X so far); "last X" against the X before compares whole periods; when the data ends
  inside the later period, both are cut to the days that have data (plan_comparison);
- a relative period wholly outside the data never gets a number: the app's own reply names
  it and where the data ends (and starts), with one button when every period of the button
  has data: for a comparison the latest such period in the data against the one before it
  (the same days when it is unfinished), else the latest single period; for a single period
  the latest such period ("last X": the latest full one); otherwise no button;
- a click on that button continues the original question for the button's dates
  (read_click); the answer names the dates, never "this month".
The single today/yesterday/this week reply with its two buttons stays in literal_days.py.
Everything here is deterministic; nothing calls the model.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

from app.ai.literal_days import (
    LOCALES,
    Continuation,
    date_of,
    mask_names,
    names_explicit_period,
    read_continuation,
)
from app.analytics.periods import (
    UNITS,
    Unit,
    is_unit_end,
    previous_full,
    same_days_before,
    unit_back,
    unit_end,
    unit_start,
)
from app.presentation.templates import (
    relative_compare_label,
    relative_patterns,
    relative_reply,
    relative_single_label,
    relative_word,
    same_days_note,
    starts_note,
)

Period = tuple[date, date]
Shape = Literal[
    "current", "last", "same_days", "before_last", "year_earlier", "days", "days_before"
]
_FLAGS = re.IGNORECASE
_A = "['’]"
_EN_UNIT = r"(?:days?|weeks?|months?|quarters?|years?)"
_FR_UNIT = r"(?:jours?|semaines?|mois|trimestres?|ann[ée]es?|ans?)"
# A count of days, weeks, months...: digits, or two to twelve written out (English and
# French): "the last six months", "past two weeks", "les trois derniers mois".
_COUNT_WORDS = (
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "deux",
    "trois",
    "quatre",
    "cinq",
    "sept",
    "huit",
    "neuf",
    "dix",
    "onze",
    "douze",
)
_COUNT = r"(?:\d+|" + "|".join(_COUNT_WORDS) + ")"
_RELATIVE = tuple(
    re.compile(p, _FLAGS)
    for p in (
        rf"(?<!\w)(?:last|past|previous|prior|this|current)\s+(?:{_COUNT}\s+)?{_EN_UNIT}(?!\w)",
        r"(?<!\w)(?:week|month|quarter|year)[\s-]to[\s-]date(?!\w)",
        r"(?<!\w)(?:wtd|mtd|qtd|ytd)(?!\w)",
        rf"(?<!\w)(?:the\s+)?(?:{_COUNT}\s+)?{_EN_UNIT}\s+before(?!\w)",
        r"(?<!\w)a\s+year\s+(?:earlier|ago|before)(?!\w)",
        rf"(?<!\w)today(?:{_A}s)?(?!\w)",
        rf"(?<!\w)yesterday(?:{_A}s)?(?!\w)",
        rf"(?<!\w){_FR_UNIT}\s+(?:derni[eè]re?s?|pr[ée]c[ée]dente?s?|pass[ée]e?s?|en\s+cours)(?!\w)",
        rf"(?<!\w)(?:{_COUNT}\s+)?derni[eè]re?s?\s+{_FR_UNIT}(?!\w)",
        rf"(?<!\w)(?:ce|cet|cette)\s+{_FR_UNIT}(?:-ci)?(?!\w)",
        r"(?<!\w)depuis\s+le\s+d[ée]but(?!\w)",
        rf"(?<!\w)(?:le|la|l{_A})\s*{_FR_UNIT}\s+(?:d{_A}avant|pr[ée]c[ée]dente?)(?!\w)",
        rf"(?<!\w)aujourd{_A}hui(?!\w)",
        r"(?<![\w-])hier(?!\w)",
        r"(?<!\w)avant-hier(?!\w)",
    )
)
_SPACES = re.compile(r"\s+")
MAX_DAYS_IN_LABEL = 3660  # a "last N days" button: N is read back from the reply's text


# ----- words -----


def relative_phrases(text: str) -> list[str]:
    """The relative-period phrases of a text, lower-case with single spaces, in order (only
    the fixed vocabulary of the patterns: words and digits)."""
    found: list[tuple[int, str]] = []
    for pattern in _RELATIVE:
        found += [
            (m.start(), _SPACES.sub(" ", m.group()).casefold()) for m in pattern.finditer(text)
        ]
    return list(dict.fromkeys(phrase for _, phrase in sorted(found)))


def names_relative(text: str) -> bool:
    return any(pattern.search(text) for pattern in _RELATIVE)


def mentions_relative(texts: Iterable[str], ignore: Iterable[str] = ()) -> str | None:
    """The first relative phrase the texts use outside the data names in ignore, or None."""
    names = list(ignore)
    for text in texts:
        phrases = relative_phrases(mask_names(text, names))
        if phrases:
            return phrases[0]
    return None


# ----- the real calendar's named periods -----


@dataclass(frozen=True)
class Named:
    """A relative period: its unit (None for N days), its shape and its dates."""

    unit: Unit | None
    shape: Shape
    period: Period
    n: int | None = None

    def word(self, locale: str) -> str:
        return relative_word(self.shape, self.unit, self.n, locale)


def named_periods(today: date) -> list[Named]:
    """The named periods counted from today (the real date in the business time zone), most
    likely meaning first."""
    out: list[Named] = []
    for unit in UNITS:
        current = (unit_start(today, unit), today)
        last = previous_full(today, unit)
        out += [
            Named(unit, "current", current),
            Named(unit, "last", last),
            Named(unit, "same_days", same_days_before(*current, unit)),
            Named(unit, "before_last", previous_full(last[0], unit)),
        ]
        if unit in ("month", "quarter"):
            start = unit_back(last[0], "year")
            out.append(Named(unit, "year_earlier", (start, unit_end(start, unit))))
    monday = unit_start(today, "week")
    out.append(Named("week", "current", (monday, monday + timedelta(days=6))))  # "this week"
    return out


def match(period: Period | None, today: date) -> list[Named]:
    """Every named period with exactly these dates; a period ending today of N days, or one
    ending N days before today, is "the last N days" or "the N days before" (n from 2)."""
    if period is None:
        return []
    found = [n for n in named_periods(today) if n.period == period]
    start, end = period
    days = (end - start).days + 1
    if end == today and days > 1:
        found.append(Named(None, "days", period, days))
    if end == today - timedelta(days=days) and days > 1:
        found.append(Named(None, "days_before", period, days))
    return found


@dataclass(frozen=True)
class Pair:
    a: Named
    b: Named

    @property
    def unit(self) -> Unit | None:
        return self.a.unit


_LATER: Mapping[Shape, tuple[Shape, ...]] = {
    "current": ("same_days", "last"),
    "last": ("before_last", "year_earlier"),
}


def match_pair(a: Period | None, b: Period | None, today: date) -> Pair | None:
    """A comparison of two relative periods (period_a the later one), or None."""
    for na in match(a, today):
        for nb in match(b, today):
            if na.unit is None:
                if na.shape == "days" and nb.shape == "days_before" and na.n == nb.n:
                    return Pair(na, nb)
                continue
            if nb.unit == na.unit and nb.shape in _LATER.get(na.shape, ()):
                return Pair(na, nb)
    return None


# ----- the latest periods in the data (the buttons) -----


def latest(unit: Unit, data_end: date) -> Period:
    """The latest unit in the data: from its first day to the data's end (unfinished when
    the data ends before its last day)."""
    return unit_start(data_end, unit), data_end


def latest_full(unit: Unit, data_end: date) -> Period:
    """The latest whole unit in the data."""
    if is_unit_end(data_end, unit):
        return latest(unit, data_end)
    return previous_full(data_end, unit)


def latest_pair(unit: Unit | None, data_end: date, n: int | None = None) -> tuple[Period, Period]:
    """The latest unit in the data against the one before it: the same days when it is
    unfinished, whole otherwise. N days: the latest N days against the N days before."""
    if unit is None:
        days = n or 1
        a = (data_end - timedelta(days=days - 1), data_end)
        return a, (a[0] - timedelta(days=days), a[0] - timedelta(days=1))
    a = latest(unit, data_end)
    return a, same_days_before(*a, unit)


def _latest_single(named: Named, data_end: date) -> tuple[Period, bool]:
    """The single period a button offers for a named period: "this X" the latest X (partial
    when unfinished), the others the latest whole X; N days the latest N days."""
    if named.unit is None:
        return latest_pair(None, data_end, named.n)[0], False
    if named.shape == "current" or named.unit == "day":
        return latest(named.unit, data_end), False
    return latest_full(named.unit, data_end), True


def _single_label(named: Named, period: Period, full: bool, locale: str) -> str:
    return relative_single_label(period, named.unit, locale, full=full, n=named.n)


# ----- the plan for a routed question -----


@dataclass(frozen=True)
class Reply:
    """The app's own reply: the text, and the button (None: no button)."""

    text: str
    button: str | None


@dataclass(frozen=True)
class Plan:
    """What runs: the periods (possibly rewritten), and the app's notes for the answer; or
    the app's reply instead of any number."""

    periods: tuple[Period, ...] = ()
    notes: tuple[str, ...] = ()
    reply: Reply | None = None


HasData = Callable[[Period], bool]


@dataclass(frozen=True)
class Coverage:
    data_start: date
    data_end: date
    has_data: HasData = field(repr=False)

    def outside(self, period: Period) -> bool:
        return period[1] < self.data_start or period[0] > self.data_end


def _shift_end(end: date, a_start: date, b_start: date, unit: Unit | None, b_end: date) -> date:
    """end moved by the distance from a_start to b_start: whole months for months, quarters
    and years (a month end matches a month end), else days; never past b_end."""
    if unit in ("month", "quarter", "year"):
        months = (a_start.year - b_start.year) * 12 + a_start.month - b_start.month
        moved = unit_back(end, "month", months)
    else:
        moved = end - (a_start - b_start)
    return max(b_start, min(moved, b_end))


def _reply(
    missing: Sequence[Named | tuple[Named, Period]],
    button: str | None,
    cov: Coverage,
    locale: str,
) -> Reply:
    named = [(m, m.period) if isinstance(m, Named) else m for m in missing]
    words = [(n.word(locale), period) for n, period in named]
    covers = any(period[0] < cov.data_start for _, period in words)
    text = relative_reply(
        words, cov.data_start, cov.data_end, locale, covers=covers, ask=button is not None
    )
    return Reply(text, button)


def plan_comparison(pair: Pair, today: date, cov: Coverage, locale: str) -> Plan:
    """A comparison of two relative periods (see the module docstring)."""
    unit = pair.unit
    a, b = pair.a.period, pair.b.period
    if pair.a.shape == "current" and unit is not None:
        a = (unit_start(today, unit), today)  # "this X" is this X so far
        b = same_days_before(*a, unit)
    outside = [(n, p) for n, p in ((pair.a, a), (pair.b, b)) if cov.outside(p)]
    if outside:
        return Plan(reply=_reply(outside, _comparison_button(pair, cov, locale), cov, locale))
    notes: list[str] = []
    if a[1] > cov.data_end >= a[0]:
        cut = cov.data_end
        a, b = (a[0], cut), (b[0], _shift_end(cut, a[0], b[0], unit, b[1]))
        notes.append(same_days_note(cov.data_end, a, b, locale))
    return Plan(periods=(a, b), notes=tuple(notes))


def _comparison_button(pair: Pair, cov: Coverage, locale: str) -> str | None:
    a, b = latest_pair(pair.unit, cov.data_end, pair.a.n)
    if cov.has_data(a) and cov.has_data(b):
        return relative_compare_label(a, b, pair.unit, locale)
    single, full = _latest_single(pair.a, cov.data_end)
    if cov.has_data(single):
        return _single_label(pair.a, single, full, locale)
    return None


def plan_single(named: Named, cov: Coverage, locale: str) -> Plan | None:
    """A single relative period: the app's reply when it lies wholly outside the data."""
    if not cov.outside(named.period):
        return None
    single, full = _latest_single(named, cov.data_end)
    button = _single_label(named, single, full, locale) if cov.has_data(single) else None
    return Plan(reply=_reply([named], button, cov, locale))


def starts_notes(
    periods: Sequence[tuple[Period, Unit | None]], data_start: date, locale: str
) -> list[str]:
    """The app's caveat for each period that starts before the data and ends inside it."""
    return [
        starts_note(period, unit, data_start, locale)
        for period, unit in periods
        if period[0] < data_start <= period[1]
    ]


def unit_of(period: Period) -> Unit | None:
    """The unit a period is a whole one of (for naming it "2025" or "Q3 2026"), or None."""
    start, end = period
    whole: tuple[Unit, ...] = ("year", "quarter", "month")
    for unit in whole:
        if unit_start(start, unit) == start and unit_end(start, unit) == end:
            return unit
    return None


# ----- the gate -----


@dataclass(frozen=True)
class Gate:
    """relative: the question's periods are relative words (the rules here apply). earlier:
    the newest earlier user turn that named a period was a click: a follow-up naming no
    period keeps its dates."""

    relative: bool
    earlier: Continuation | None = None


def gate(question: str, turns: Sequence[Any]) -> Gate:
    """The gate for a new question (turns: the conversation's completed turns, oldest
    first)."""
    if names_explicit_period(question):
        return Gate(False)
    if names_relative(question):
        return Gate(True)
    for i in range(len(turns) - 1, -1, -1):
        turn = turns[i]
        if turn.role != "user":
            continue
        clicked = read_click(turn.content, turns[:i])
        if clicked is not None:
            return Gate(False, clicked)
        if names_explicit_period(turn.content):
            return Gate(False)
        if names_relative(turn.content):
            return Gate(True)
    return Gate(False)


# ----- a button of the reply, clicked -----


def button_candidates(
    data_end: date, numbers: Iterable[int]
) -> list[tuple[str, tuple[Period, ...]]]:
    """Every button the relative reply can offer for data ending on data_end, in every
    business locale: (label, periods)."""
    found: list[tuple[str, tuple[Period, ...]]] = []
    for locale in LOCALES:
        for unit in UNITS:
            a, b = latest_pair(unit, data_end)
            found.append((relative_compare_label(a, b, unit, locale), (a, b)))
            part = latest(unit, data_end)
            found.append((relative_single_label(part, unit, locale, full=False), (part,)))
            whole = latest_full(unit, data_end)
            found.append((relative_single_label(whole, unit, locale, full=True), (whole,)))
        for n in numbers:
            a, b = latest_pair(None, data_end, n)
            found.append((relative_compare_label(a, b, None, locale), (a, b)))
            found.append((relative_single_label(a, None, locale, full=False, n=n), (a,)))
    return found


def _numbers(text: str) -> set[int]:
    """Whole numbers named in a reply (the N of "the last N days"), bounded."""
    out = set()
    for digits in re.findall(r"(?<![\d.,])\d{1,4}(?![\d.,])", text):
        if 1 < int(digits) <= MAX_DAYS_IN_LABEL:
            out.add(int(digits))
    return out


def read_relative_click(question: str, turns: Sequence[Any]) -> Continuation | None:
    """The original question and the button's dates when question is the button of the
    app's relative reply, the newest assistant turn; None otherwise.

    Like literal_days.read_continuation: the reply is recognised by its template whatever
    dates it shows, and the label is mapped back to dates by making every button it could
    show from the data end the reply names, so a click still works after another dataset
    version was made current."""
    newest = next((i for i in range(len(turns) - 1, -1, -1) if turns[i].role == "assistant"), None)
    if newest is None or newest == 0 or turns[newest - 1].role != "user":
        return None
    saved = turns[newest].answer_json or {}
    clarification = saved.get("clarification") if saved.get("kind") == "clarification" else None
    if not isinstance(clarification, Mapping):
        return None
    options = [o for o in clarification.get("options") or [] if isinstance(o, str)]
    wanted = question.strip().casefold()
    if wanted not in {o.strip().casefold() for o in options}:
        return None
    text = str(clarification.get("question") or "")
    for language in ("en", "fr"):
        for pattern in relative_patterns(language):
            found = pattern.match(text)
            data_end = date_of(found.group("last")) if found else None
            if data_end is None:
                continue
            for label, periods in button_candidates(data_end, _numbers(text)):
                if label.casefold() == wanted:
                    original = turns[newest - 1].content
                    return Continuation(
                        original,
                        None,
                        periods[0],
                        periods[1] if len(periods) > 1 else None,
                        tuple(relative_phrases(original)),
                    )
    return None


def imitates_reply(text: str) -> bool:
    """Whether text has the form of the app's own relative reply (security review L1): a
    model-written clarification never may, so its options are never read as the app's
    buttons."""
    return any(p.match(text) for lang in ("en", "fr") for p in relative_patterns(lang))


def read_click(question: str, turns: Sequence[Any]) -> Continuation | None:
    """A click on a button of the literal-day reply or of the relative reply, or None."""
    return read_continuation(question, turns) or read_relative_click(question, turns)
