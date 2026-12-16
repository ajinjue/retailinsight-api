"""The verdict check of outlier_check's focus answers (owner decision 2026-12-16).

For one short asked period ("Was Nov 30 unusual?") the result has data.focus: unusual true,
false or null (no verdict: no rows, or too little history). An AI answer must
- name the asked period in its headline, exactly as displayed (the result's period),
- answer yes or no only as focus.unusual says: a leading "Yes,"/"No," ("Oui,"/"Non,") or a
  sentence saying the period was (not) unusual must match it, and with no verdict neither
  may appear (a question that is not yes/no is never forced to start with Yes or No),
- name the history it was compared with (data.baseline) in the headline or details,
otherwise the draft is regenerated once and then templated, like a grounding failure.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.ai.grounding import Problem
from app.presentation.answer import StructuredAnswer
from app.presentation.format import format_period
from app.schemas.analysis import PresentedResult

_LEADING = re.compile(r"^\W*(yes|no|oui|non)\s*[,.!:;]", re.IGNORECASE)
_SAYS_NO = re.compile(
    r"\b(?:not|never)\s+(?:\w+\s+)?unusual|\bno(?:thing)?\s+(?:\w+\s+)?unusual"
    r"|\bpas\s+(?:\w+\s+)?inhabituel|\brien\s+d['’]inhabituel|\baucune?\s+(?:\w+\s+)?inhabituel",
    re.IGNORECASE,
)
_SAYS_UNUSUAL = re.compile(r"\bunusual(?:ly)?\b|\binhabituel", re.IGNORECASE)
_SPACES = re.compile(r"[\s\u00a0\u202f\u2009]+")


def _plain(text: str) -> str:
    return _SPACES.sub(" ", text).casefold()


def _claim(headline: str) -> bool | None:
    """What the headline says about the period: True (unusual), False (not), None."""
    leading = _LEADING.match(headline)
    if leading:
        return leading.group(1).casefold() in ("yes", "oui")
    if _SAYS_NO.search(headline):
        return False
    if _SAYS_UNUSUAL.search(headline):
        return True
    return None


def verdict_problems(answer: StructuredAnswer, result: PresentedResult) -> tuple[Problem, ...]:
    """The verdict check's problems for an answer to a focus result (none otherwise)."""
    data: Any = result.data if isinstance(result.data, Mapping) else {}
    focus = data.get("focus") if result.tool_name == "outlier_check" else None
    if not isinstance(focus, Mapping):
        return ()
    problems: list[Problem] = []
    period = result.display.date_range
    if period and _plain(period) not in _plain(answer.headline):
        problems.append(Problem("verdict", period))
    claim = _claim(answer.headline)
    unusual = focus.get("unusual")
    if claim is not None and (unusual is None or claim != unusual):
        problems.append(Problem("verdict", "yes" if claim else "no"))
    baseline = data.get("baseline") or {}
    if baseline.get("start") and baseline.get("end"):
        shown = format_period(baseline["start"], baseline["end"], result.display.locale)
        if not any(_plain(shown) in _plain(text) for text in answer.texts()):
            problems.append(Problem("verdict", shown))
    return tuple(problems)
