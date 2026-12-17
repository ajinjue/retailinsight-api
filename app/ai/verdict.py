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

from app.ai.context import comparison_period
from app.ai.grounding import Problem
from app.presentation.answer import StructuredAnswer
from app.schemas.analysis import PresentedResult

_LEADING = re.compile(r"^\W*(yes|no|oui|non)\s*[,.!:;]", re.IGNORECASE)
# A negation up to four words before "unusual" ("wasn't unusual", "not at all unusual",
# "nothing stood out as unusual", "n'était pas du tout inhabituel").
_NEGATION = (
    r"(?:\b(?:not|never|no|nothing|none|without|pas|rien|aucune?|jamais)\b|n['’]t\b)"
    r"(?:\W+\w+){0,4}?\W+(?:unusual|inhabituel)"
)
_SAYS_NO = re.compile(_NEGATION, re.IGNORECASE)
# "whether" or "if" before "unusual" asks rather than says ("too little data to say whether").
_ASKS = re.compile(r"\b(?:whether|if|si)\b(?:\W+\w+){0,6}?\W+(?:unusual|inhabituel)", re.IGNORECASE)
_SAYS_UNUSUAL = re.compile(r"\bunusual(?:ly)?\b|\binhabituel", re.IGNORECASE)
_SPACES = re.compile(r"[\s\u00a0\u202f\u2009]+")


def _plain(text: str) -> str:
    return _SPACES.sub(" ", text).casefold()


def _claim(headline: str) -> bool | None:
    """What the headline says about the period: True (unusual), False (not), None."""
    leading = _LEADING.match(headline)
    if leading:
        return leading.group(1).casefold() in ("yes", "oui")
    if _ASKS.search(headline):
        return None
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
    shown = comparison_period(result)
    if shown is not None and not _names_history(answer, result, shown):
        problems.append(Problem("verdict", shown))
    return tuple(problems)


def _names_history(answer: StructuredAnswer, result: PresentedResult, shown: str) -> bool:
    """The comparison period as one period ("Nov 2–29, 2026"), or its first and last dates
    each as shown ("Nov 2, 2026" ... "Nov 29, 2026"), in the headline or details."""
    text = _plain(" ".join(answer.texts()))
    if _plain(shown) in text:
        return True
    values = result.display.values
    ends = [values.get("baseline.start"), values.get("baseline.end")]
    return all(end and _plain(end) in text for end in ends)
