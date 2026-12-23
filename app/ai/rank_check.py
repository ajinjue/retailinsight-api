"""The ranking check of answers about groups (owner decision 2026-12-23).

A group the answer calls best, highest, first, second, third ... last, lowest or worst (French:
meilleur, plus élevé, premier, deuxième ... dernier, plus faible, pire) must have that rank in
the result, ties included. The ranks come from the result's own values: rank 1 is the highest
value; "first", "second" and "last" follow the order the result lists (highest first, or
lowest first for a bottom list or an ascending sort).

Only a clearly linked claim is checked: a clause (text between , ; : . ! ? and dashes) that
names exactly one group and holds the rank word, with no negation before it and not relative
to another group ("the next lowest"). An ordinal followed by a period word ("last month",
"first half", "premier trimestre") is about time and passes, and so does any clause naming
no group or several groups ("Mississauga and Toronto Downtown generated the largest share").
Group labels are masked before rank words are looked for, so a label holding one ("First Aid
Kit", "Best Buy") never trips the check. In a top or bottom list that does not show every
group, claims about the other end (the lowest of a top-5 list) cannot be checked and pass.

A failing draft is regenerated once, told why in the escaped feedback data, then the templated
answer is used. Applies to group_by_dimension and top_bottom_n answers.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.ai.grounding.report import Problem
from app.presentation.answer import StructuredAnswer
from app.presentation.ranking import ranking
from app.schemas.analysis import PresentedResult

RANKING = "ranking"
# Sent back with a rejected draft, inside the escaped feedback data (not prompt text).
RANKING_DETAIL = (
    "A group called best, highest, first, second, third, last, lowest or worst must have that "
    'rank in "ranking" (rank 1 is the highest value; ties share a rank). Check each group\'s '
    "rank before naming it, or leave the rank out."
)
_S = r"[\s\u00a0\u202f\u2009]+"
# Clause breaks: punctuation and dashes, not brackets ("Bookmarks (3)" is one label and
# "($196.00)" belongs to its group) and not "and" ("Mississauga and Toronto Downtown
# generated the largest share" is one joint claim: a clause naming two groups is skipped).
# Only punctuation followed by a space or the end breaks a clause, so "$196,985.52" stays whole.
_CLAUSES = re.compile(r"[,;:.!?](?=\s|$)|[\u2013\u2014]|\s-\s")
# A rank relative to another group ("the next lowest", "les suivants") is not checked.
_RELATIVE = re.compile(
    r"(?<!\w)(?:next|after|following|suivante?s?|ensuite|apr[e\u00e8]s)[\s\u00a0\u202f\u2009]*$"
)
_ORDINALS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
    "premier": 1,
    "première": 1,
    "premiere": 1,
    "deuxième": 2,
    "deuxieme": 2,
    "seconde": 2,
    "troisième": 3,
    "troisieme": 3,
    "quatrième": 4,
    "cinquième": 5,
    "sixième": 6,
    "septième": 7,
    "huitième": 8,
    "neuvième": 9,
    "dixième": 10,
}
_ORDINAL_WORDS = "|".join(sorted(_ORDINALS, key=len, reverse=True))
_HIGH = r"best|highest|strongest|biggest|largest|meilleure?s?|plus\s+élevée?s?|plus\s+forte?s?"
_LOW = r"worst|lowest|weakest|smallest|slowest|pire|plus\s+faibles?|plus\s+basse?s?"
_LAST = r"last|dernière|dernier|derniere"
_PERIOD = (
    r"month|months|week|weeks|year|years|quarter|quarters|half|day|days|period|time|times"
    r"|mois|semaines?|années?|ans?|trimestres?|moitiés?|jours?|fois|période"
)
_RANK_WORD = re.compile(
    rf"(?<!\w)(?:(?P<nth>{_ORDINAL_WORDS}|\d+(?:st|nd|rd|th|e|er|re|\u00e8me))"
    rf"(?:(?:{_S}|-)(?P<nth_side>highest|best|lowest|worst))?"
    rf"|(?P<high>{_HIGH})|(?P<low>{_LOW})|(?P<last>{_LAST}))(?!\w)",
    re.IGNORECASE,
)
_PERIOD_AFTER = re.compile(rf"^{_S}(?:{_PERIOD})(?!\w)", re.IGNORECASE)
_NEGATION = re.compile(
    r"(?<!\w)(?:not|never|no|ne|n['’]|pas|jamais|aucun(?:e)?)(?!\w)|n['’]t(?!\w)", re.IGNORECASE
)
_SPACES = re.compile(r"[\s\u00a0\u202f\u2009]+")
Claim = tuple[str, str, str, int | None]  # label, rank word, kind, position


def _plain(text: str) -> str:
    return _SPACES.sub(" ", text).casefold()


def _label_pattern(label: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(_plain(label))}(?:s|es)?(?!\w)")


def _claims(clause: str, labels: Sequence[tuple[str, re.Pattern[str]]]) -> list[Claim]:
    """(label, word, kind, nth) for a clause that names exactly one group."""
    named = [(label, p) for label, p in labels if p.search(clause)]
    if len({label for label, _ in named}) != 1:
        return []
    label = named[0][0]
    masked = clause
    for _, pattern in labels:
        masked = pattern.sub(" ", masked)
    found: list[Claim] = []
    for match in _RANK_WORD.finditer(masked):
        before = masked[: match.start()]
        if _NEGATION.search(before) or _RELATIVE.search(before):
            continue
        word = match.group(0)
        # A bare ordinal before a period word is about time; "second-highest day" is a rank.
        ordinal = (match.group("nth") is not None and not match.group("nth_side")) or (
            match.group("last") is not None
        )
        if ordinal and _PERIOD_AFTER.match(masked[match.end() :]):
            continue  # "last month", "first half", "premier trimestre"
        if match.group("high"):
            found.append((label, word, "high", None))
        elif match.group("low"):
            found.append((label, word, "low", None))
        elif match.group("last"):
            found.append((label, word, "last", None))
        else:
            raw = match.group("nth").casefold()
            digits = re.match(r"\d+", raw)
            nth = int(digits.group(0)) if digits else _ORDINALS.get(raw)
            side = (match.group("nth_side") or "").casefold()
            kind = "nth_low" if side in ("lowest", "worst") else "nth_high" if side else "nth"
            found.append((label, word, kind, nth))
    return found


def ranking_problems(answer: StructuredAnswer, result: PresentedResult) -> tuple[Problem, ...]:
    """The ranking check's problems (none when the result has no ranked groups)."""
    found = ranking(result)
    if found is None:
        return ()
    labels = sorted(
        ((g.label, _label_pattern(g.label)) for g in found.groups),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    problems: list[Problem] = []
    for text in answer.texts():
        for clause in _CLAUSES.split(_plain(text)):
            for label, word, kind, nth in _claims(clause, labels):
                if nth is not None and not 1 <= nth <= len(found.groups):
                    problems.append(Problem(RANKING, f"{label}: {word}"))
                    continue
                if found.holds(label, kind, nth) is False:
                    problems.append(Problem(RANKING, f"{label}: {word}"))
    return tuple(problems)
