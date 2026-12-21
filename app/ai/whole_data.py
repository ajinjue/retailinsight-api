"""A claim that an answer covers every row, made while rows without a date were left out.

When a result's undated_rows warning says rows were left out, an explanation that says it
covers the whole file or dataset ("the whole file", "the entire dataset", "all rows in the
file", "tout le fichier", "l'ensemble du fichier") is false; the draft is rejected (failure kind
"whole_data") and regenerated, then the templated answer is used. "All rows" or "toutes les
lignes" alone is not checked: in an answer about a period it is usually true ("all 1,204 rows
last month"), so it cannot be checked reliably (code review). A negated phrase ("not all rows
in the file are included", "pas tout le fichier") is accepted. Paraphrases outside the list are
not caught; the app's own caveat says how many rows were left out in every answer anyway.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.ai.grounding.report import Problem
from app.presentation.undated import undated_warning
from app.schemas.analysis import PresentedResult

_S = r"\s+"  # Python's \s also matches no-break and narrow no-break spaces
_NUMBER = rf"(?:\d[\d,.\s]*{_S})?"
_PHRASES = re.compile(
    r"(?<!\w)(?:"
    # English: the file or dataset as a whole
    rf"(?:the{_S})?(?:whole|entire|complete|full){_S}(?:file|dataset|data{_S}set)"
    rf"|(?:the{_S})?(?:whole|entire){_S}data"
    rf"|all{_S}(?:of{_S})?(?:the{_S})?(?:rows|records|lines|data){_S}in{_S}(?:the|this){_S}"
    r"(?:file|dataset)"
    rf"|every{_S}(?:row|record|line){_S}(?:in|of){_S}(?:the|this){_S}(?:file|dataset)"
    # French
    rf"|tout{_S}le{_S}fichier|le{_S}fichier{_S}(?:entier|complet)"
    rf"|l['’]ensemble{_S}du{_S}fichier|la{_S}totalité{_S}du{_S}fichier"
    rf"|(?:tout{_S}le|l['’]ensemble{_S}du){_S}jeu{_S}de{_S}données"
    rf"|toutes{_S}les{_S}(?:lignes|données){_S}du{_S}fichier"
    r")(?!\w)",
    re.IGNORECASE,
)
# A negation just before ("not all rows", "pas toutes les lignes") or, in French, "ne"/"n'"
# just after ("toutes les lignes ne sont pas incluses").
_NEGATED_BEFORE = re.compile(
    rf"(?:(?<!\w)(?:not|never|pas|jamais)|n't)(?:{_S}[^\W\d_]+)?{_S}$", re.IGNORECASE
)
_NEGATED_AFTER = re.compile(rf"^(?:{_S}[^\W\d_]+)?{_S}(?:ne|n['’])", re.IGNORECASE)


WHOLE_DATA = "whole_data"
# Sent back with a rejected draft, inside the escaped feedback data (not prompt text).
WHOLE_DATA_DETAIL = (
    "Rows without a date were left out of this result (see the undated_rows warning), so the "
    "answer must not say it covers the whole file or dataset."
)


def leaves_rows_out(result: PresentedResult) -> bool:
    undated = undated_warning(result.warnings)
    return undated is not None and undated.included is False


def whole_data_problems(texts: Iterable[str], result: PresentedResult) -> tuple[Problem, ...]:
    """Whole-data claims in the answer when the result left rows out (else none)."""
    if not leaves_rows_out(result):
        return ()
    problems: list[Problem] = []
    for text in texts:
        for found in _PHRASES.finditer(text):
            before, after = text[: found.start()], text[found.end() :]
            if _NEGATED_BEFORE.search(before) or _NEGATED_AFTER.match(after):
                continue
            problems.append(Problem(WHOLE_DATA, found.group(0)))
    return tuple(problems)
