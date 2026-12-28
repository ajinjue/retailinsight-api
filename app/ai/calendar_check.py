"""The calendar check of answers grouped per day by a column Enrich derived from the date
(owner decisions 2026-12-22).

A per-day comparison by weekday, weekend, holiday or time of year:
- must say the values are per day: "per day" (or "a day", "each day", "daily"; French "par
  jour", "chaque jour", "quotidien") once in the headline and once in each detail that states
  a group's value (a value cell of the result table), not beside every number;
- must not claim a cause: "boost", "drive", "cause", "because of", "due to", "thanks to",
  "lead to", "result in", "effect of", "impact of" (French "grâce à", "à cause de", "en raison
  de", "entraîne", "provoque", "stimule", "fait augmenter") are refused unless negated just
  before ("does not cause", "ne provoque pas" is caught by "ne");
- must not name the overall number of days with sales (calendar_days.with_sales) as the
  divisor in a sentence about dividing ("each day's total divided by its 548 calendar days":
  TD-103): each group is divided by its own days. The same number elsewhere ("across 548
  days") is true and passes.
Words that are part of a column name, a data label (a group or a filter value) or a holiday
name are masked first ("USB
drive", "Boxing Day"), so a label never trips the check. A failing draft is regenerated once,
told why in the escaped feedback data (never prompt text), then the templated answer is used.
The app's own detail and caveats say the same in every answer anyway.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from app.ai.grounding.report import Problem
from app.presentation.answer import StructuredAnswer
from app.schemas.analysis import PresentedResult

CALENDAR = "calendar"
# Sent back with a rejected draft, inside the escaped feedback data (not prompt text).
CALENDAR_DETAIL = (
    "These values are averages per day with recorded sales: say per day (French: par jour) "
    "in the headline and in each detail that gives a group's value, and never say or imply "
    "that a day of the week, a weekend, a holiday or a season causes, boosts or drives sales; "
    "describe the difference only. Each group's total is divided by its own days (the table's "
    "days column): never name the overall number of days as the divisor."
)
_S = r"[\s\u00a0\u202f\u2009]+"
_CAUSAL = re.compile(
    r"(?<!\w)(?:"
    r"boost(?:s|ed|ing)?|caus(?:e|es|ed|ing)|driv(?:e|es|en|ing)|drove"
    rf"|because{_S}of|due{_S}to|thanks{_S}to|lead(?:s|ing)?{_S}to|led{_S}to"
    rf"|result(?:s|ed|ing)?{_S}in|(?:the{_S})?(?:effect|impact){_S}of|attributable{_S}to"
    r"|stimulat(?:e|es|ed|ing)"
    rf"|grâce{_S}(?:à|aux?)|à{_S}cause{_S}(?:de|des|du)|en{_S}raison{_S}(?:de|des|du)"
    r"|entraîn(?:e|ent|er|é|ée|és|ées)|provoqu(?:e|ent|er|é|ée|és|ées)|stimul(?:e|ent|er|é|ée)"
    rf"|f(?:ait|aient|ont){_S}(?:augmenter|baisser|grimper|chuter)|l['’]effet{_S}(?:de|des|du)"
    rf"|l['’]impact{_S}(?:de|des|du)"
    r")(?!\w)",
    re.IGNORECASE,
)
# A negation of the verb: right before the causal word or at most two words before it, with
# no punctuation in between ("does not cause", "isn't really driven", "ne provoque",
# "n'entraîne"). "Weekends, not weekdays, drive sales" negates "weekdays", not the verb.
_NEGATED = re.compile(
    r"(?:(?<!\w)(?:not|never|no|nor|without|ne|n['’]|sans|pas|aucun(?:e)?|ni)|n['’]t)"
    rf"(?:{_S}[^\s,.;:!?]+){{0,2}}?(?:{_S})?$",
    re.IGNORECASE,
)
# A negated claim about a clause: "does not mean that ...", "doesn't show that ...", "ne prouve
# pas que ...", "n'implique pas que ..." with no punctuation up to the causal word.
_NOT_CLAIMED = re.compile(
    r"(?:(?<!\w)(?:not|never)|n['’]t|(?<!\w)pas)"
    rf"(?:{_S}(?:mean|show|prove|imply|suggest|necessarily|that|que|qu['’]|whether|si))+"
    r"(?:[^,.;:!?]*)$",
    re.IGNORECASE,
)
_PER_DAY = re.compile(
    rf"(?<!\w)(?:per(?:{_S}|-|{_S}-{_S})day|a{_S}day|each{_S}day|daily|per{_S}calendar{_S}day"
    rf"|par{_S}jour|chaque{_S}jour|quotidien(?:ne)?s?|journali(?:er|ère|ers|ères))(?!\w)",
    re.IGNORECASE,
)
_SPACES = re.compile(r"[\s\u00a0\u202f\u2009]+")
# A sentence about dividing: "divided by", "divides", "divisé par", "divisée".
_DIVIDING = re.compile(r"(?<!\w)(?:divid\w*|divis\w*)(?!\w)", re.IGNORECASE)
_SENTENCES = re.compile(r"[^.;!?]+")


def _plain(text: str) -> str:
    return _SPACES.sub(" ", text).casefold()


def applies(result: PresentedResult) -> bool:
    grouping = result.grouping or {}
    return isinstance(grouping.get("calendar"), str) and grouping.get("normalise") == "per_day"


def _labels(result: PresentedResult) -> list[str]:
    """Text never checked: column names (raw and readable), table labels and holiday names."""
    found: set[str] = set()
    grouping = result.grouping or {}
    names = [grouping.get("dimension"), *(f.column for f in result.filters)]
    for item in result.filters:  # filter values are data labels too ("USB drive")
        values = item.value if isinstance(item.value, list | tuple) else [item.value]
        found |= {v for v in values if isinstance(v, str)}
    if result.metric is not None:
        names.append(result.metric.column)
    for name in names:
        if isinstance(name, str):
            found |= {name, name.replace("_", " ")}
    table = result.display.table
    if table is not None and "key" in table.columns:
        at = table.columns.index("key")
        found |= {row[at] for row in table.rows}
    data: Any = result.data if isinstance(result.data, Mapping) else {}
    for row in data.get("rows") or ():
        if isinstance(row, Mapping) and isinstance(row.get("key"), str):
            found.add(row["key"])
    return sorted((f for f in found if f), key=len, reverse=True)


def _masked(text: str, labels: Iterable[str]) -> str:
    plain = _plain(text)
    for label in labels:
        plain = plain.replace(_plain(label), " ")
    return plain


def _group_values(result: PresentedResult) -> list[str]:
    table = result.display.table
    if table is None or "value" not in table.columns:
        return []
    at = table.columns.index("value")
    return [_plain(row[at]) for row in table.rows if row[at]]


def calendar_problems(answer: StructuredAnswer, result: PresentedResult) -> tuple[Problem, ...]:
    """The calendar check's problems (none when the result is not per day by a calendar
    column)."""
    if not applies(result):
        return ()
    labels = _labels(result)
    values = _group_values(result)
    problems: list[Problem] = []
    texts = [answer.headline, *answer.details, *answer.caveats]
    for text in texts:
        masked = _masked(text, labels)
        for found in _CAUSAL.finditer(masked):
            before = masked[: found.start()]
            if _NEGATED.search(before) or _NOT_CLAIMED.search(before):
                continue
            problems.append(Problem(CALENDAR, found.group(0)))
    problems.extend(_overall_divisor(texts, result))
    states = [answer.headline, *answer.details]
    for text in states:
        plain = _plain(text)
        if any(v in plain for v in values) and not _PER_DAY.search(_masked(text, labels)):
            problems.append(Problem(CALENDAR, "per day"))
    return tuple(problems)


def _overall_divisor(texts: Iterable[str], result: PresentedResult) -> list[Problem]:
    """TD-103: the overall count of days with sales named in a sentence about dividing, when
    no group has that many days of its own."""
    overall = result.display.values.get("calendar_days.with_sales")
    table = result.display.table
    if not overall or table is None or "days" not in table.columns:
        return []
    at = table.columns.index("days")
    if overall in {row[at] for row in table.rows}:
        return []
    number = re.compile(r"(?<![\w.,])" + re.escape(_plain(overall)) + r"(?!\w|[.,]\d)")
    found = []
    for text in texts:
        for sentence in _SENTENCES.findall(_plain(text)):
            if _DIVIDING.search(sentence) and number.search(sentence):
                found.append(Problem(CALENDAR, overall))
    return found
