"""The comparison check (owner decision 2026-12-28): how a compare_periods answer states the
change.

"Sales in November 2026 were -$4,232.86 (-2.3%) compared with October 2026" reads as if sales
were negative, and "down -$3,459.90" is a double negative. So:
- the headline gives the current amount first and then the change ("Sales were $181,212.17 in
  November 2026, a change of -$4,232.86 (-2.3%) from October 2026"): each change or
  percentage change display string in the headline must come after the current value
  (value_a) of the row it belongs to, the overall comparison or one group of a comparison by
  a dimension (a headline about one group gives that group's current value first). When a
  change string belongs to several rows, any of them may come first. A headline with no change
  string passes, and a grouped headline never needs the overall total;
- no text puts a direction or a verb of being right before a signed number ("down -$3,459.90",
  "were -$4,232.86", "rose +5.0%", "baisse de -4 232,86 $").
A zero base has no percentage (a dash, never required); a percentage measure (gross margin)
changes in points, whose display strings are checked the same way. A failing draft is
regenerated once, told why in the escaped feedback data, then the templated answer is used.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from app.ai.grounding.report import Problem
from app.presentation.answer import StructuredAnswer
from app.presentation.format import DASH
from app.schemas.analysis import PresentedResult

HEADLINE_ORDER = "headline_order"
# Sent back with a rejected draft, inside the escaped feedback data (not prompt text).
HEADLINE_ORDER_DETAIL = (
    "Give the current period's value first, then the change, for example: Sales were $X in "
    "<period>, a change of -$Y (-Z%) from <base period>. For one group, give that group's "
    "current value before its change. Never put up, down, rose, fell, was or were (French: "
    "hausse, baisse, était) directly before a signed number."
)
_SPACES = re.compile(r"[\s\u00a0\u202f\u2009]+")
_SIGNED = r"[-+]\s?[^\s\d]{0,4}\s?\d"
_DIRECTION = re.compile(
    r"(?<!\w)(?:up|down|rose|risen|fell|fallen|grew|dropped|declined|decreased|increased"
    r"|gained|lost|jumped|slipped|climbed"
    r"|hausse|baisse|augment\w*|diminu\w*|recul\w*|progress\w*|chut\w*|grimp\w*)"
    rf"(?:\s+(?:by|of|to|de|d['’]|à|du|des))?\s*{_SIGNED}",
    re.IGNORECASE,
)
# "Sales were -$4,232.86": a verb of being before a signed number, unless the subject is the
# change itself ("the change was -$70.00", "la variation était de -70,00 $").
_BEING = re.compile(
    rf"(?<!\w)(?:is|are|was|were|est|sont|était|étaient|a\s+été|ont\s+été)(?:\s+de)?\s*{_SIGNED}",
    re.IGNORECASE,
)
_CHANGE_SUBJECT = re.compile(
    r"(?:change|difference|variation|écart|différence)\s*(?:\w+\s*){0,2}$", re.IGNORECASE
)


def _plain(text: str) -> str:
    return _SPACES.sub(" ", text).replace("\u2212", "-")


def _rows(result: PresentedResult) -> list[tuple[str, list[str]]]:
    """(current value, [change strings]) of the overall comparison and of each group."""
    rows: list[tuple[str, list[str]]] = []
    values = result.display.values
    current = values.get("period_a.value")
    if current and current != DASH:
        rows.append((current, [values.get("change", DASH), values.get("pct_change", DASH)]))
    table = result.display.table
    if table is not None and "value_a" in table.columns and "change" in table.columns:
        at = {name: i for i, name in enumerate(table.columns)}
        for cells in table.rows:
            changes = [cells[at["change"]]]
            if "pct_change" in at:
                changes.append(cells[at["pct_change"]])
            rows.append((cells[at["value_a"]], changes))
    return [
        (_plain(value), [t for c in changes if c and c != DASH for t in _tokens(_plain(c))])
        for value, changes in rows
        if value and value != DASH
    ]


_NUMBER_FIRST = re.compile(r"^[-+]\S*\d")


def _tokens(change: str) -> list[str]:
    """A change as it may be written: whole, and its signed number alone when words follow
    ("-0.8 percentage points" is also written "-0.8 points")."""
    found = _NUMBER_FIRST.match(change)
    if found and any(ch.isalpha() for ch in change[found.end() :]):
        return [change, found.group(0)]
    return [change]


def _owners(rows: Iterable[tuple[str, list[str]]]) -> Mapping[str, list[str]]:
    owners: dict[str, list[str]] = {}
    for value, changes in rows:
        for change in changes:
            owners.setdefault(change, []).append(value)
    return owners


def _occurrences(text: str, token: str) -> list[int]:
    """Where token appears in text as a whole number (no digit or separator glued on)."""
    found = []
    for match in re.finditer(re.escape(token), text):
        after = text[match.end() : match.end() + 1]
        if after and (
            after.isdigit() or (after in ".," and text[match.end() + 1 : match.end() + 2].isdigit())
        ):
            continue
        found.append(match.start())
    return found


def headline_problems(answer: StructuredAnswer, result: PresentedResult) -> tuple[Problem, ...]:
    """The comparison check's problems (none for other tools)."""
    if result.tool_name != "compare_periods":
        return ()
    problems: list[Problem] = []
    for text in answer.texts():
        plain = _plain(text)
        for found in _DIRECTION.finditer(plain):
            problems.append(Problem(HEADLINE_ORDER, found.group(0)))
        for found in _BEING.finditer(plain):
            if not _CHANGE_SUBJECT.search(plain[: found.start()]):
                problems.append(Problem(HEADLINE_ORDER, found.group(0)))
    headline = _plain(answer.headline)
    for change, values in _owners(_rows(result)).items():
        for at in _occurrences(headline, change):
            before = headline[:at]
            if not any(value in before for value in values):
                problems.append(Problem(HEADLINE_ORDER, change))
                break
    return tuple(problems)
