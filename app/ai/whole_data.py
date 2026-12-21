"""A claim that an answer covers every row, made while rows without a date were left out.

When a result's undated_rows warning says rows were left out, an explanation that speaks of
"the whole file", "all rows" or "toutes les lignes" is false; the draft is rejected (failure
kind "whole_data") and regenerated, then the templated answer is used. The phrases are a fixed
English and French list; a negated phrase ("not all rows are included", "toutes les lignes ne
sont pas incluses", "pas toutes les lignes") is accepted. Paraphrases outside the list are not
caught; the app's own caveat says how many rows were left out in every answer anyway.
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
    # English
    rf"(?:the{_S})?(?:whole|entire|complete|full){_S}(?:file|dataset|data{_S}set)"
    rf"|(?:the{_S})?(?:whole|entire){_S}data"
    rf"|all{_S}(?:of{_S})?(?:the{_S})?{_NUMBER}(?:rows|records|lines|transactions|data)"
    rf"|every{_S}(?:single{_S})?(?:row|record|line|transaction)"
    # French
    rf"|tout{_S}le{_S}fichier|le{_S}fichier{_S}(?:entier|complet)"
    rf"|l['’]ensemble{_S}(?:du{_S}fichier|des{_S}(?:données|lignes|transactions))"
    rf"|la{_S}totalité{_S}(?:du{_S}fichier|des{_S}(?:données|lignes|transactions))"
    rf"|toutes{_S}les{_S}{_NUMBER}(?:lignes|données|transactions)"
    rf"|chaque{_S}(?:ligne|transaction)"
    r")(?!\w)",
    re.IGNORECASE,
)
# A negation just before ("not all rows", "pas toutes les lignes") or, in French, "ne"/"n'"
# just after ("toutes les lignes ne sont pas incluses").
_NEGATED_BEFORE = re.compile(
    rf"(?:(?<!\w)(?:not|never|pas|jamais)|n't)(?:{_S}[^\W\d_]+)?{_S}$", re.IGNORECASE
)
_NEGATED_AFTER = re.compile(rf"^(?:{_S}[^\W\d_]+)?{_S}(?:ne|n['’])", re.IGNORECASE)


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
            problems.append(Problem("whole_data", found.group(0)))
    return tuple(problems)
