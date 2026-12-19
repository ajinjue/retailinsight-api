"""The grounding check for control text (TD-064): clarifications and refusals.

The routing call's own text (an ask_clarification question and its options, a
report_unsupported reason, missing fields and suggestion, or plain text with no tool call)
carries no result, so it may only use numbers the routing call was given:

- the numbers, dates and digit-bearing words of the user's question,
- the dataset's column names (raw and readable, so "region_2024" is a name, not a number),
- the dates the dataset context named: its coverage (first and last date), the anchor date,
  the comparison periods and the calendar or chosen days, and the months and years between
  each start and end (so "Jun 2025 to Nov 2026", "November 2026", "Oct 1 to Nov 30, 2026"
  and "Year to date (2026)" pass when the data covers them),
- the number of options offered, as a plain number or number word,
- any day, month, quarter or year fully inside the data's coverage (owner, 2026-12-19); a
  period partly or wholly outside it still fails unless the context named it.

Three wordings pass in their own words only (owner decisions, 2026-12-19), before the checks:
- "last/past/previous N days|weeks|months" (or "last N or M days"), "the N days|weeks|months
  before|earlier|prior", "(les) N (ou M) derniers|dernières|précédents jours|semaines|mois",
  "les N jours précédents", and "top/bottom N", with each N (digits or a number word) within
  the parameter models' limits (last_n_days in days, weeks or months; top_bottom_n's n); a
  currency mark, % or amount word right after "top/bottom N" keeps N checked. A bare limit
  ("50", "3,660") in other words gets nothing;
- "two"/"2"/"deux" right before periods, columns, measures or values (and the French nouns);
- in missing fields only (scales=True): a scale "N-M" / "N to M" / "N à M" (1 <= N < M <= 10)
  right next to scale, score, rating, note, échelle, stars or étoiles.

The checks themselves are the answer checks (app/ai/grounding/__init__.py, _check_texts):
the same number, date, rank, number-word and quantity-word rules, in the business locale.
Text that fails is replaced by the caller with the app's own template; the problems quote
the text, so only their kinds may be logged.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from pydantic import BaseModel

from app.ai.context import RoutingInput
from app.ai.grounding import _check_texts
from app.ai.grounding.allowed import _add_range, _Allowed, _column, _iso
from app.ai.grounding.dates import _date_patterns, _month_names
from app.ai.grounding.numbers import (
    _AMOUNT_AFTER,
    _core_pattern,
    _has,
    _mark_after,
    _Number,
    _token,
)
from app.ai.grounding.report import GroundingReport, Problem
from app.ai.grounding.text import _ISO_DATE, _mask, _normal
from app.ai.grounding.words import _NUMBER_WORDS, _TAIL_ONLY, _number_words
from app.analytics.params import DateRange
from app.analytics.tools.top_bottom_n import TopBottomNParams


def _field_max(model: type[BaseModel], name: str) -> int:
    """The upper bound (le) a parameter model sets on one field."""
    for item in model.model_fields[name].metadata:
        bound = getattr(item, "le", None)
        if isinstance(bound, int):
            return bound
    raise ValueError(f"{model.__name__}.{name} has no upper bound")  # pragma: no cover


MAX_DAYS = _field_max(DateRange, "n")  # last_n_days
MAX_TOP = _field_max(TopBottomNParams, "n")
# The longest last_n_days period in each unit, rounded down.
_UNIT_MAX = {"day": MAX_DAYS, "week": MAX_DAYS // 7, "month": MAX_DAYS // 30}
_PERIOD = re.compile(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})")
_WORD_WITH_DIGIT = re.compile(r"[^\s()\[\]{}«»\"“”,;:!?]+")
_MAX_QUESTION_RANK = 1000


@dataclass(frozen=True)
class ControlFacts:
    """What the routing call was shown that control text may repeat (see the docstring)."""

    question: str
    columns: Sequence[str]
    locale: str
    currency: str
    anchor_date: date | None = None
    coverage: tuple[date, date] | None = None
    # Comparison periods as the routing context sends them ("2026-10-01..2026-11-30" plus a
    # mark), and the calendar days and chosen period (ISO dates in their values).
    periods: Mapping[str, str] = field(default_factory=dict)
    days: Mapping[str, str] = field(default_factory=dict)
    options: int = 0  # how many options the clarification offers ("which of these three?")


def routing_facts(routing: RoutingInput, coverage: tuple[date, date] | None) -> ControlFacts:
    """The facts of the routing context the call was sent (app/ai/context.routing_context)."""
    business = routing.business
    return ControlFacts(
        question=routing.question,
        columns=[c.column_name for c in routing.columns],
        locale=business.locale,
        currency=business.currency,
        anchor_date=routing.anchor_date,
        coverage=coverage,
        periods=dict(routing.periods or {}),
        days={
            **{f"calendar.{k}": v for k, v in (routing.calendar_days or {}).items()},
            **{f"chosen.{k}": v for k, v in (routing.chosen_period or {}).items()},
        },
    )


def with_options(facts: ControlFacts, options: int) -> ControlFacts:
    return replace(facts, options=options)


MIN_OPTIONS_KEPT = 2  # fewer options left after dropping: the app's own rephrase text


@dataclass(frozen=True)
class CheckedClarification:
    """A clarification as checked: the options kept, and whether the template replaces it.

    problems quote the text: only their kinds may be logged."""

    offered: int
    kept: list[str] = field(repr=False)
    templated: bool
    problems: tuple[Problem, ...] = field(default=(), repr=False)

    @property
    def dropped(self) -> int:
        return self.offered - len(self.kept)


def check_clarification(
    question: str, options: Sequence[str], facts: ControlFacts
) -> CheckedClarification:
    """Each option checked on its own (one that fails is dropped), then the question, which
    may name how many options are left. The template replaces the whole clarification when
    the question fails or options were offered and fewer than MIN_OPTIONS_KEPT remain."""
    offered = with_options(facts, len(options))
    reports = [check_control_text([o], offered) for o in options]
    kept = [o for o, r in zip(options, reports, strict=True) if r.ok]
    asked = check_control_text([question], with_options(facts, len(kept)))
    problems = (*asked.problems, *(p for r in reports for p in r.problems))
    templated = not asked.ok or (bool(options) and len(kept) < MIN_OPTIONS_KEPT)
    return CheckedClarification(len(options), kept, templated, problems)


def refusal_problems(
    reason: str, missing: Sequence[str], suggestion: str, facts: ControlFacts
) -> tuple[Problem, ...]:
    """A refusal's problems; missing fields may name a rating scale ("1-5 score")."""
    return (
        *check_control_text([reason, suggestion], facts).problems,
        *check_control_text(missing, facts, scales=True).problems,
    )


def check_control_text(
    texts: Iterable[str], facts: ControlFacts, *, scales: bool = False
) -> GroundingReport:
    """Every number in the texts accounted for by the facts (see the module docstring).
    scales: the texts are missing fields, where a rating scale ("1-5 score") may be named."""
    masked = [_mask_wordings(_normal(t.replace("−", "-")), facts, scales=scales) for t in texts]
    return _check_texts(masked, control_allowed(facts), facts.locale, facts.currency)


# ----- the wordings that pass in their own words -----

_SPACE = r"[\s\u00a0\u202f]+"
_NUMBER_WORD = "|".join(sorted([*_NUMBER_WORDS, *_TAIL_ONLY], key=len, reverse=True))
_JOINED = r"[\s\u00a0-]+(?:et[\s\u00a0-]+)?"


def _n(name: str) -> str:
    """N as digits or a number in words (one word or a compound), in a named group."""
    return rf"(?P<{name}>\d{{1,5}}|(?:{_NUMBER_WORD})(?:{_JOINED}(?:{_NUMBER_WORD}))?)"


_EN_UNIT = r"(?P<unit>days?|weeks?|months?)"
_FR_UNIT = r"(?P<unit>jours|semaines|mois)"
_FR_BEFORE = r"(?:derni[eè]re?s|pr[eé]c[eé]dente?s)"
_RECENT = (
    # "last 30 days", "past 12 months", "last 30 or 90 days"
    re.compile(
        rf"(?<!\w)(?:last|past|previous){_SPACE}{_n('n')}(?:{_SPACE}or{_SPACE}{_n('m')})?"
        rf"{_SPACE}{_EN_UNIT}(?!\w)",
        re.IGNORECASE,
    ),
    # "the 30 days before", "the 3 months prior"
    re.compile(
        rf"(?<!\w)the{_SPACE}{_n('n')}{_SPACE}{_EN_UNIT}{_SPACE}(?:before|earlier|prior)(?!\w)",
        re.IGNORECASE,
    ),
    # "30 derniers jours", "les 30 ou 90 derniers jours", "12 précédents mois"
    re.compile(
        rf"(?<!\w){_n('n')}(?:{_SPACE}ou{_SPACE}{_n('m')})?{_SPACE}{_FR_BEFORE}{_SPACE}"
        rf"{_FR_UNIT}(?!\w)",
        re.IGNORECASE,
    ),
    # "les 30 jours précédents"
    re.compile(rf"(?<!\w){_n('n')}{_SPACE}{_FR_UNIT}{_SPACE}{_FR_BEFORE}(?!\w)", re.IGNORECASE),
)
_TOP = re.compile(rf"(?<!\w)(?:top|bottom){_SPACE}{_n('n')}(?!\w)", re.IGNORECASE)
_PAIR = re.compile(
    rf"(?<![\w$€£¥.,+\-−])(?P<n>two|2|deux){_SPACE}"
    r"(?:periods|columns|measures|values|p[eé]riodes|colonnes|mesures|valeurs)(?!\w)",
    re.IGNORECASE,
)
_SCALE_WORD = r"(?:scale|score|rating|note|[eé]chelle|star|[eé]toile)s?"
_SCALE_RANGE = r"(?P<a>10|[1-9])[\s\u00a0]*(?:-|–|to|à)[\s\u00a0]*(?P<b>10|[1-9])(?![\d.,%])"
_SCALE = re.compile(
    rf"(?<![\w$€£¥.,+\-−]){_SCALE_RANGE}{_SPACE}{_SCALE_WORD}(?!\w)"
    rf"|(?<!\w){_SCALE_WORD}{_SPACE}(?:(?:of|from|de|sur){_SPACE})?"
    rf"(?<![\w$€£¥.,+\-−]){_SCALE_RANGE.replace('?P<a>', '?P<c>').replace('?P<b>', '?P<d>')}",
    re.IGNORECASE,
)
_UNITS = {
    "day": "day",
    "week": "week",
    "month": "month",
    "jour": "day",
    "semaine": "week",
    "mois": "month",
}


def _count(text: str) -> int | None:
    """N written as digits, or as one number in words ("thirty", "quatre-vingt-dix")."""
    if text.isdigit():
        return int(text)
    found = list(_number_words(text))
    if len(found) == 1 and found[0][1].casefold() == text.casefold():
        return found[0][0]
    return None


def _mask_n(text: str, found: re.Match[str], limit: int) -> str:
    """Each N of the wording (n, and m in a list) masked when it is within the limit."""
    for name in ("n", "m"):
        if name not in found.re.groupindex or found[name] is None:
            continue
        n = _count(found[name])
        if n is not None and 1 <= n <= limit:
            text = _mask(text, found.start(name), found.end(name))
    return text


def _unit(word: str) -> str:
    folded = word.casefold()
    return _UNITS[folded if folded == "mois" else folded.rstrip("s")]


def _mask_wordings(text: str, facts: ControlFacts, *, scales: bool) -> str:
    for pattern in _RECENT:
        for found in list(pattern.finditer(text)):
            text = _mask_n(text, found, _UNIT_MAX[_unit(found["unit"])])
    for found in list(_TOP.finditer(text)):
        after = text[found.end() :]
        if _AMOUNT_AFTER.match(after) or _mark_after(facts.locale).match(after):
            continue  # "top 10%", "top 10 $": an amount, checked as one
        text = _mask_n(text, found, MAX_TOP)
    for found in list(_PAIR.finditer(text)):
        text = _mask(text, found.start("n"), found.end("n"))
    if scales:
        for found in list(_SCALE.finditer(text)):
            a, b = (found["a"], found["b"]) if found["a"] else (found["c"], found["d"])
            if int(a) < int(b):
                start = found.start("a") if found["a"] else found.start("c")
                end = found.end("b") if found["b"] else found.end("d")
                text = _mask(text, start, end)
    return text


def control_allowed(facts: ControlFacts) -> _Allowed:
    allowed = _Allowed()
    for name in facts.columns:
        _column(allowed, name, facts.locale)
    if facts.coverage is not None:
        _add_range(allowed, *facts.coverage)
        _allow_coverage(allowed, *facts.coverage)
    if facts.anchor_date is not None:
        _add_range(allowed, facts.anchor_date, facts.anchor_date)
    for text in [*facts.periods.values(), *facts.days.values()]:
        _allow_period_text(allowed, str(text))
    _allow_question(allowed, facts)
    if facts.options:
        allowed.structural.add(facts.options)
    allowed.numbers.update(_Number(Decimal(n), "plain", False) for n in allowed.structural)
    return allowed


def _allow_coverage(allowed: _Allowed, first: date, last: date) -> None:
    """Every day inside the data's coverage (owner decision 3): a day, or a day range such as
    a quarter ("Jul 1–Sep 30, 2026"), the data holds. Months and years come from _add_range."""
    day = first
    while day <= last:
        allowed.dates.add(day)
        day += timedelta(days=1)


def _allow_period_text(allowed: _Allowed, text: str) -> None:
    found = _PERIOD.search(text)
    if found and _iso(found[1]) and _iso(found[2]):
        _add_range(allowed, date.fromisoformat(found[1]), date.fromisoformat(found[2]))
        return
    for found_day in _ISO_DATE.finditer(text):
        if _iso(found_day.group()):
            day = date.fromisoformat(found_day.group())
            _add_range(allowed, day, day)


def _allow_question(allowed: _Allowed, facts: ControlFacts) -> None:
    """The question's own numbers (as written and as plain numbers), number words, dates and
    digit-bearing words ("Q3", "region_2024", "SKU-42"), which the reply may repeat."""
    text = _normal(facts.question.replace("−", "-"))
    ranks: list[int] = []
    for found in _core_pattern(facts.locale).finditer(text):
        number, _ = _token(text, found.start(), found.end(), facts.locale, facts.currency)
        if number is None or number.kind == "other_currency":
            continue
        allowed.numbers.update({number, _Number(abs(number.value), "plain", False)})
        if number.value == number.value.to_integral_value() and number.value > 0:
            ranks.append(int(number.value))
    for value, _ in _number_words(text):
        allowed.structural.add(value)
        ranks.append(value)
    allowed.max_rank = max([r for r in ranks if r <= _MAX_QUESTION_RANK] or [0])
    for word in _WORD_WITH_DIGIT.findall(text):
        word = word.strip(".'’")
        if _has(word, str.isdigit) and _has(word, str.isalpha):
            allowed.phrases.append(word)
    _allow_question_dates(allowed, text)


def _allow_question_dates(allowed: _Allowed, text: str) -> None:
    """Dates the question names; a day or month without a year counts for each year the data
    covers."""
    years = sorted({y for y, _ in allowed.months})
    for found in _ISO_DATE.finditer(text):
        if _iso(found.group()):
            day = date.fromisoformat(found.group())
            _add_range(allowed, day, day)
    for pattern in _date_patterns():
        for found in pattern.finditer(text):
            parts = found.groupdict()
            month = _month_names()[parts["m"].casefold().rstrip(".")]
            year_text = parts.get("y")
            for year in [int(year_text)] if year_text else years:
                allowed.months.add((year, month))
                for key in ("d1", "d2"):
                    if parts.get(key):
                        try:
                            allowed.dates.add(date(year, month, int(parts[key])))
                        except ValueError:
                            continue
