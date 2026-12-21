"""Category spelling variants: which spellings of a column look like the same category.

Shared by the profile's category_variants warning and the merge_category_variants cleaning
step, so the warning and the proposed merges always agree.
"""

from __future__ import annotations

import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass

_MIN_ABBREVIATION = 3


@dataclass(frozen=True)
class VariantGroup:
    canonical: str  # the most frequent spelling (ties: the greater string)
    variants: list[str]  # the other spellings, in first-seen order


def _fold_accents(value: str) -> str:
    """Accents and invisible characters (control and format, such as U+200B) removed."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(
        c
        for c in decomposed
        if not unicodedata.combining(c) and unicodedata.category(c) not in ("Cc", "Cf")
    )


def _key(value: str) -> str:
    """Case, spacing, accents, invisible characters and "and" against "&" do not make a
    different category."""
    return " ".join(_fold_accents(value).casefold().split()).replace(" and ", " & ")


def _merge_abbreviations(groups: dict[str, list[str]]) -> None:
    for key in [k for k in groups if k.endswith(".")]:
        stem = key[:-1]
        if len(stem) < _MIN_ABBREVIATION:
            continue
        targets = [k for k in groups if k != key and k.startswith(stem)]
        if len(targets) == 1:
            groups[targets[0]].extend(groups.pop(key))


def variant_groups(counts: Counter[str]) -> list[VariantGroup]:
    """Groups of two or more spellings that look like one category."""
    groups: dict[str, list[str]] = defaultdict(list)
    for spelling in counts:
        groups[_key(spelling)].append(spelling)
    _merge_abbreviations(groups)
    found = []
    for spellings in groups.values():
        if len(spellings) > 1:
            canonical = max(spellings, key=lambda s: (counts[s], s))
            found.append(VariantGroup(canonical, [s for s in spellings if s != canonical]))
    return found
