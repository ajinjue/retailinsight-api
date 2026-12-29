"""Literal days: "today", "yesterday" and "this week" mean the real calendar (owner decision
2026-12-16), in the business time zone, never the anchor date (the latest date in the data).

The app finds the words before routing (find) and gives the model their real dates
(calendar_days in the routing context). It decides only after routing, from the period the
model chose (judge), so a word that is not the period asked about ("What's the weather
today?", "Today I want to see last month's sales") keeps the normal answer. When the routed
period is the literal one and lies wholly outside the data, the app writes the reply itself
(templates.literal_day_text): no analysis runs and no figure is shown. A button of that reply
continues the original question for the chosen dates (read_continuation).

Everything here is deterministic text matching; its known limits are TD-062.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import cache
from typing import Any, Literal

from babel import dates as babel_dates

from app.analytics.params import ParameterError, resolve_time_zone
from app.presentation.format import format_date, format_period
from app.presentation.templates import LATEST_DAYS, literal_label, literal_text
from app.schemas.analysis import PresentedResult

Kind = Literal["today", "yesterday", "this_week"]
KINDS: tuple[Kind, ...] = ("today", "yesterday", "this_week")
Period = tuple[date, date]
Verdict = Literal["ok", "buttons", "suspect"]
Width = Literal["wide", "abbreviated"]
LANGUAGES = ("en", "fr")
LOCALES = ("en-CA", "fr-CA", "en-US", "en-GB")
MIN_YEAR, MAX_YEAR, MAX_YEARS = 1900, 2100, 2

_APOSTROPHE = "['’]"
_FLAGS = re.IGNORECASE

# Quoted text is a value, not a period: "…", “…”, «…», and '…' or ‘…’ only when the quote
# opens after a space (or at the start) and closes before a space, punctuation or the end.
# An apostrophe between letters ("today's", "Today's Special") never opens or closes one.
_QUOTED = re.compile(
    r'"[^"\n]*"|“[^”\n]*”|«[^»\n]*»'
    r"|(?:(?<=^)|(?<=[\s(\[]))['‘](?:[^'‘’\n]|(?<=\w)['’](?=\w))*['’](?=$|[\s.,;:!?)\]])",
    re.MULTILINE,
)
# A "to date" form ("up to today", "jusqu'à aujourd'hui") means the whole data, not the day.
# Searched in the TO_DATE_WINDOW characters before the word only (security review L2).
_TO_DATE = re.compile(
    rf"(?:\b(?:up\s+to|until|till|through|thru|as\s+of)|\bjusqu{_APOSTROPHE}(?:\s*(?:à|a))?)\s*$",
    _FLAGS,
)
TO_DATE_WINDOW = 40
_WORDS: tuple[tuple[Kind, re.Pattern[str]], ...] = (
    ("today", re.compile(rf"(?<!\w)today(?:{_APOSTROPHE}s)?(?!\w)", _FLAGS)),
    ("today", re.compile(rf"(?<!\w)aujourd{_APOSTROPHE}hui(?!\w)", _FLAGS)),
    ("yesterday", re.compile(rf"(?<!\w)yesterday(?:{_APOSTROPHE}s)?(?!\w)", _FLAGS)),
    ("yesterday", re.compile(r"(?<![\w-])hier(?!\w)", _FLAGS)),  # not "avant-hier"
    ("this_week", re.compile(rf"(?<!\w)this\s+week(?:{_APOSTROPHE}s)?(?!\w)", _FLAGS)),
    ("this_week", re.compile(r"(?<!\w)cette\s+semaine(?!\w)", _FLAGS)),
)
_UNIT_EN = r"(?:days?|weeks?|weekends?|months?|quarters?|years?)"
_UNIT_FR = r"(?:jours?|semaines?|mois|trimestres?|ann[ée]es?|ans?)"
_WEEKDAYS = (
    r"(?:mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?"
    r"|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)"
)
# Periods other than the literal ones (searched after those are masked).
_OTHER_PERIODS = tuple(
    re.compile(p, _FLAGS)
    for p in (
        rf"(?<!\w)(?:last|past|previous|prior|next|this|current|coming)\s+(?:\d+\s+)?{_UNIT_EN}(?!\w)",
        rf"(?<!\w)(?:last|past|previous|next|this|on)\s+{_WEEKDAYS}(?!\w)",
        r"(?<!\w)(?:month|year|quarter|week)[\s-]to[\s-]date(?!\w)",
        r"(?<!\w)(?:ytd|mtd|qtd)(?!\w)",
        r"(?<!\w)[QT][1-4](?!\w)",
        r"(?<!\d)(?:19|20)\d{2}(?!\d)",
        r"(?<!\w)weekends?(?!\w)",
        rf"(?<!\w){_UNIT_FR}\s+(?:derni[eè]re?s?|pr[ée]c[ée]dente?s?|pass[ée]e?s?|prochaine?s?|en\s+cours)(?!\w)",
        rf"(?<!\w)(?:\d+\s+)?derni[eè]re?s?\s+{_UNIT_FR}(?!\w)",
        rf"(?<!\w)(?:ce|cet|cette)\s+{_UNIT_FR}(?!\w)",
        rf"(?<!\w){_WEEKDAYS}\s+derni[eè]r",
        r"(?<!\w)depuis\s+le\s+d[ée]but(?!\w)",
    )
)
# A numeric date: ISO, or day/month/year; day/month without a year only after a date word
# ("on 3/11"), so "SKU 10-12" and "24/7 gift cards" are not dates (code review).
_NUMERIC_DATE = (
    r"(?<!\d)(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4})(?!\d)"
    r"|\b(?:on|since|from|until|before|after|le|du|au|depuis)\s+\d{1,2}/\d{1,2}(?![\d/])"
)
_MONTH_AFTER = (
    r"(?:in|of|since|during|for|until|from|mid|early|late|en|de|du|depuis|pendant|"
    rf"d{_APOSTROPHE}|jusqu{_APOSTROPHE}en|fin|d[ée]but)"
)


@cache
def _months(widths: tuple[Width, ...] = ("wide", "abbreviated")) -> str:
    names: set[str] = {"sept"} if "abbreviated" in widths else set()
    for locale in ("en_CA", "fr_CA"):
        for width in widths:
            for name in babel_dates.get_month_names(width, "format", locale).values():
                names.add(name.casefold().rstrip("."))
    return "(?:" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")\.?"


@cache
def _calendar_date() -> re.Pattern[str]:
    """A calendar date: "Nov 30", "30 nov. 2026", "1er mars", "2026-11-30", "30/11/2026".
    A day before an abbreviated month needs its period or a year ("2 dec stores" is not
    one); a full month name needs neither."""
    month, day = _months(), r"\d{1,2}(?:er|st|nd|rd|th)?"
    wide = _months(("wide",))
    abbreviated = _months(("abbreviated",)).removesuffix(r"\.?")
    return re.compile(
        rf"(?<!\w)(?:{month}\s+\d{{1,2}}(?!\d)|{day}\s+{wide}(?!\w)"
        rf"|{day}\s+{abbreviated}(?:\.|\s+\d{{4}}(?!\d)))|{_NUMERIC_DATE}",
        _FLAGS,
    )


@cache
def _named_month() -> re.Pattern[str]:
    """A month that names a period: with a year, or after "in", "en", "of" and the like.
    "May" and "mars" alone are ordinary words ("What may explain ...")."""
    month = _months()
    return re.compile(rf"(?<!\w)(?:{month}\s+\d{{4}}(?!\d)|{_MONTH_AFTER}\s+{month}(?!\w))", _FLAGS)


def _blank(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


@dataclass(frozen=True)
class Found:
    """The literal words of a question (outside quotes) and what else it names."""

    kinds: tuple[Kind, ...]  # each kind once, in order of appearance
    other_period: bool  # another period is named ("last month", "May 3", "2026")
    explicit_date: bool  # a calendar date is named ("Nov 30", "2026-11-30")

    @property
    def strict(self) -> bool:
        """One literal period and nothing else: any other routed period is suspect."""
        return len(self.kinds) == 1 and not self.other_period


def _hits(text: str, *, to_date: bool = False) -> list[tuple[int, int, Kind]]:
    """(start, end, kind) of each literal word in text, in order; "to date" forms ("up to
    today") excluded unless to_date."""
    hits: list[tuple[int, int, Kind]] = []
    for kind, pattern in _WORDS:
        for match in pattern.finditer(text):
            before = text[max(0, match.start() - TO_DATE_WINDOW) : match.start()]
            if to_date or not _TO_DATE.search(before):
                hits.append((match.start(), match.end(), kind))
    return sorted(hits)


def find(question: str) -> Found | None:
    """The literal periods a question names outside quotes, or None."""
    text = _QUOTED.sub(lambda m: " " * len(m.group()), question)
    hits = _hits(text)
    if not hits:
        return None
    for start, end, _ in hits:
        text = _blank(text, start, end)
    explicit = bool(_calendar_date().search(text))
    other = (
        explicit
        or bool(_named_month().search(text))
        or any(pattern.search(text) for pattern in _OTHER_PERIODS)
    )
    return Found(tuple(dict.fromkeys(kind for _, _, kind in hits)), other, explicit)


_YEAR_OR_QUARTER = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)|(?<!\w)[QT][1-4](?!\w)", _FLAGS)


def names_explicit_period(question: str) -> bool:
    """Whether a question names a period by its dates outside quotes: a calendar date ("Nov
    30", "2026-11-30"), a month that names a period ("November 2026", "in March"), a year or a
    quarter ("Q3")."""
    text = _QUOTED.sub(lambda m: " " * len(m.group()), question)
    return bool(
        _calendar_date().search(text)
        or _named_month().search(text)
        or _YEAR_OR_QUARTER.search(text)
    )


def mask_names(text: str, ignore: Iterable[str]) -> str:
    """text with each data name in ignore blanked (a product "Today's Special" is no word)."""
    names = sorted({n for n in ignore if n and n.strip()}, key=len, reverse=True)
    for name in names:
        text = re.sub(
            rf"(?<!\w){re.escape(name)}(?!\w)", lambda m: " " * len(m.group()), text, flags=_FLAGS
        )
    return text


def mentions(texts: Iterable[str], kind: Kind, ignore: Iterable[str] = ()) -> bool:
    """Whether the texts use the word of kind (in English or French) outside the data names
    in ignore (a product called "Today's Special" is not the word "today")."""
    names = sorted({n for n in ignore if n and n.strip()}, key=len, reverse=True)
    for text in texts:
        for name in names:
            text = re.sub(
                rf"(?<!\w){re.escape(name)}(?!\w)",
                lambda m: " " * len(m.group()),
                text,
                flags=_FLAGS,
            )
        # Every use counts here, "through today" too (code review).
        if any(k == kind for _, _, k in _hits(text, to_date=True)):
            return True
    return False


# ----- the calendar -----


def calendar_days(now: datetime, time_zone: str | None) -> dict[Kind, Period]:
    """The real dates of each kind for an aware instant in the business time zone (an
    unknown zone falls back like the tools'); weeks start on Monday like the week grain."""
    zone, _ = resolve_time_zone(time_zone)
    return days_from(now.astimezone(zone).date())


def days_from(today: date) -> dict[Kind, Period]:
    """Each kind's dates counted from a given day (the real today, or the anchor date)."""
    yesterday = today - timedelta(days=1)
    monday = today - timedelta(days=today.weekday())
    return {
        "today": (today, today),
        "yesterday": (yesterday, yesterday),
        "this_week": (monday, monday + timedelta(days=6)),
    }


@dataclass(frozen=True)
class LiteralPeriods:
    """A question's literal words with their real dates and the data's coverage."""

    found: Found
    real: Mapping[Kind, Period]
    anchor: Mapping[Kind, Period]  # the same words counted from the anchor date (the bug)
    data_start: date
    data_end: date

    def outside(self, kind: Kind) -> bool:
        start, end = self.real[kind]
        return end < self.data_start or start > self.data_end

    def partial(self, kind: Kind) -> bool:
        start, end = self.real[kind]
        return not self.outside(kind) and (start < self.data_start or end > self.data_end)

    def context(self) -> dict[str, str]:
        """calendar_days for the routing context, marked like the comparison periods."""
        out: dict[str, str] = {}
        for kind in KINDS:
            start, end = self.real[kind]
            text = start.isoformat() if start == end else f"{start.isoformat()}..{end.isoformat()}"
            mark = (
                " (no data)"
                if self.outside(kind)
                else " (partly outside the data)"
                if self.partial(kind)
                else ""
            )
            out[kind] = text + mark
        return out


def word(kind: Kind, question: str) -> str:
    """The word in the question's language ("today", "hier"), always written as the app
    writes it (never the question's own spacing or case: security review L3)."""
    for k, pattern in _WORDS:
        if k == kind:
            match = pattern.search(question)
            if match:
                french = match.group().casefold()[:1] in ("a", "h", "c")
                return literal_text(f"literal.{kind}", "fr" if french else "en")
    return literal_text(f"literal.{kind}", "en")


# ----- after routing -----


@dataclass(frozen=True)
class Judgement:
    verdict: Verdict
    kind: Kind | None = None


def judge(
    periods: LiteralPeriods,
    ranges: Sequence[Period | None],
    *,
    comparison: bool,
    filter_values: Sequence[Any] = (),
    retry_left: bool = False,
    outlier: bool = False,
) -> Judgement:
    """What the app does with the routed periods (the calendar periods before clipping).

    - "buttons": the routed period is a literal one that lies wholly outside the data (one
      period only; a comparison is refused by the tool, naming the real dates); or, with no
      retry left, outlier_check over no date range for a lone literal word whose real dates
      have no data ("Were there unusual sales today?" is never judged on the whole data).
    - "suspect": the question names one literal period and nothing else, but the routing
      chose another period (any other: the anchor day, last_month, explicit dates) or, while
      a retry is left, no date range at all; or, in a question naming no calendar date, the
      routing counted a literal word from the anchor date. The routing retry is told the
      real dates (and to use no date range if the word is not the period asked about).
    - "ok": anything else (no date range after the retry, a covered literal period, a filter
      on a value that contains the word, or a question where the word is not the period).
    """
    found = periods.found
    if _filters_name(found, filter_values):
        return Judgement("ok")
    chosen = [r for r in ranges if r is not None]
    matched = next((k for k in found.kinds if periods.real[k] in chosen), None)
    if matched is not None:
        buttons = periods.outside(matched) and not comparison
        return Judgement("buttons", matched) if buttons else Judgement("ok")
    if not chosen and not comparison:
        return _no_range(periods, takes_period=bool(ranges), retry_left=retry_left, outlier=outlier)
    suspect = _suspect(periods, chosen)
    return Judgement("suspect", suspect) if suspect is not None else Judgement("ok")


def _no_range(
    periods: LiteralPeriods, *, takes_period: bool, retry_left: bool, outlier: bool
) -> Judgement:
    """No date range for a tool that takes one (owner review, 2026-12-17): suspect on the
    first attempt for a lone literal word; after the retry it is answered normally ("Today I
    want to see total sales by store"), except outlier_check whose real dates have no data."""
    found = periods.found
    if not takes_period or not found.strict:
        return Judgement("ok")
    kind = found.kinds[0]
    if retry_left:
        return Judgement("suspect", kind)
    if outlier and periods.outside(kind):
        return Judgement("buttons", kind)
    return Judgement("ok")


def _filters_name(found: Found, filter_values: Sequence[Any]) -> bool:
    """A routed filter value contains the word: a value from the data ("Today's Special")."""
    # The word itself, as a word: "Cashier 2" does not contain "hier" (code review).
    texts = [v for v in filter_values if isinstance(v, str)]
    return any(k in found.kinds for t in texts for _, _, k in _hits(t, to_date=True))


def _suspect(periods: LiteralPeriods, chosen: Sequence[Period]) -> Kind | None:
    found = periods.found
    if found.strict:
        return found.kinds[0]
    if not found.explicit_date:
        for kind in found.kinds:
            if periods.anchor[kind] != periods.real[kind] and periods.anchor[kind] in chosen:
                return kind
    return None


def retry_message(kind: Kind, question: str, period: Period, *, comparison: bool) -> str:
    """The tool error that sends the routing back once with the real dates (paths, dates and
    the word only; no data)."""
    start, end = period
    dates = f"start {start.isoformat()} and end {end.isoformat()}"
    said = word(kind, question)
    otherwise = "keep only the periods the question names" if comparison else "use no date range"
    return (
        f'Invalid parameters: "{said}" means {dates} (calendar_days), the real calendar, never '
        f'the anchor date or another period. If "{said}" is the period asked about, use exactly '
        f"{dates}, even when marked (no data). If it is not the period asked about, {otherwise}."
    )


# ----- a button of the reply, clicked -----


@dataclass(frozen=True)
class Continuation:
    """A clicked button: the original question and the dates chosen for it.

    A literal-day button (kind "today", ...) chooses one period for its word. A button of the
    relative-period reply (app/ai/relative_periods.py, kind None) chooses one period, or two
    for a comparison (period_b), in place of the relative words of the question (words, in
    the app's own vocabulary)."""

    question: str
    kind: Kind | None
    period: Period
    period_b: Period | None = None
    words: tuple[str, ...] = ()

    @property
    def periods(self) -> tuple[Period, ...]:
        return (self.period,) if self.period_b is None else (self.period, self.period_b)

    @property
    def word(self) -> str:
        """The replaced words: the literal word as the original question wrote it ("today",
        "hier"), or the relative words ("this month / last month")."""
        if self.kind is not None:
            return word(self.kind, self.question)
        return " / ".join(self.words)

    def payload(self, locale: str) -> dict[str, str]:
        """chosen_period for the explanation call: the dates and the words they replace."""
        if self.period_b is None:
            return {"dates": format_period(*self.period, locale), "replaces": self.word}
        return {
            "period_a": format_period(*self.period, locale),
            "period_b": format_period(*self.period_b, locale),
            "replaces": self.word,
        }

    def routing(self) -> dict[str, str]:
        """chosen_period for the routing context: ISO dates and the words they replace."""
        start, end = self.period
        if self.period_b is None:
            return {"start": start.isoformat(), "end": end.isoformat(), "replaces": self.word}
        b_start, b_end = self.period_b
        return {
            "a_start": start.isoformat(),
            "a_end": end.isoformat(),
            "b_start": b_start.isoformat(),
            "b_end": b_end.isoformat(),
            "replaces": self.word,
        }


@cache
def _reply_patterns() -> tuple[tuple[re.Pattern[str], Kind], ...]:
    patterns: list[tuple[re.Pattern[str], Kind]] = []
    for lang in LANGUAGES:
        for key in ("literal.ends", "literal.covers"):
            template = re.escape(literal_text(key, lang))
            for kind in KINDS:
                body = (
                    template.replace(re.escape("{first}"), "(?P<first>.+?)")
                    .replace(re.escape("{last}"), "(?P<last>.+?)")
                    .replace(re.escape("{word}"), re.escape(literal_text(f"literal.{kind}", lang)))
                )
                patterns.append((re.compile(f"^{body}$"), kind))
    return tuple(patterns)


def imitates_literal_reply(text: str) -> bool:
    """Whether text has the form of the app's own literal-day reply (security review step 7.4,
    B-L1): a model-written clarification never may, so its options are never read as the app's
    buttons."""
    return any(pattern.match(text) for pattern, _ in _reply_patterns())


def date_of(text: str) -> date | None:
    """The date format.format_date wrote as text, in any business locale (its exact inverse:
    every day of the years the text names is formatted and compared). Bounded: years 1900 to
    2100 only, at most MAX_YEARS of them (security review L1: the saved text could be an
    imitation written by the model)."""
    years = {int(y) for y in re.findall(r"(?<!\d)\d{4}(?!\d)", text)}
    years = {y for y in years if MIN_YEAR <= y <= MAX_YEAR}
    if not years or len(years) > MAX_YEARS:
        return None
    for locale in LOCALES:
        for year in sorted(years):
            day = date(year, 1, 1)
            while day.year == year:
                if format_date(day, locale) == text:
                    return day
                day += timedelta(days=1)
    return None


def _clicked(label: str, data_end: date) -> Period | None:
    """The dates of a button label for a reply whose data ended on data_end."""
    wanted = label.strip().casefold()
    for locale in LOCALES:
        for days in range(LATEST_DAYS):
            period = (data_end - timedelta(days=days), data_end)
            if literal_label(period, locale).casefold() == wanted:
                return period
    return None


def read_continuation(question: str, turns: Sequence[Any]) -> Continuation | None:
    """The original question and the chosen dates when question is a button of the app's
    literal-day reply, the newest assistant turn; None otherwise (the normal path).

    The reply is recognised by its template whatever date it shows, and the label is mapped
    back to dates by formatting candidate dates exactly as the labels were made, so a click
    still works after a new dataset version (whose data may end elsewhere)."""
    newest = next((i for i in range(len(turns) - 1, -1, -1) if turns[i].role == "assistant"), None)
    if newest is None or newest == 0 or turns[newest - 1].role != "user":
        return None
    saved = turns[newest].answer_json or {}
    clarification = saved.get("clarification") if saved.get("kind") == "clarification" else None
    if not isinstance(clarification, Mapping):
        return None
    options = [o for o in clarification.get("options") or [] if isinstance(o, str)]
    if question.strip().casefold() not in {o.strip().casefold() for o in options}:
        return None
    text = str(clarification.get("question") or "")
    for pattern, kind in _reply_patterns():
        match = pattern.match(text)
        if match is None:
            continue
        data_end = date_of(match.group("last"))
        period = _clicked(question, data_end) if data_end is not None else None
        if period is not None:
            return Continuation(turns[newest - 1].content, kind, period)
    return None


def data_names(result: PresentedResult) -> list[str]:
    """Text values from the data that a result shows (table cells, filter values, group
    names): an answer may repeat them even when they contain a literal word."""
    names: list[str] = []
    table = result.display.table
    if table is not None:
        names += [cell for row in table.rows for cell in row]
    for f in result.filters:
        values = f.value if isinstance(f.value, list) else [f.value]
        names += [v for v in values if isinstance(v, str)]
    names += [v for v in (result.grouping or {}).values() if isinstance(v, str)]
    return names


class LiteralPeriodError(ParameterError):
    """The routing chose another period for a literal word (judge: "suspect"); the message
    goes back to the routing retry, and after the retry the app decides (orchestrator)."""

    def __init__(self, message: str, kind: Kind, *, comparison: bool) -> None:
        super().__init__(message)
        self.kind = kind
        self.comparison = comparison
