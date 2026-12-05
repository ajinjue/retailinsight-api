"""Quality warnings (PRD FR-10) computed from the typed columns and their profiles.

Warning messages are fixed text with counts only; the data values a warning is about (for
example the spelling variants) go in its values list, so they stay marked as data.
"""

from __future__ import annotations

from collections import Counter, defaultdict

import pandas as pd

from app.profiling.jsonsafe import MAX_TEXT
from app.schemas.datasets import ColumnProfile, ColumnRole, QualityWarning

HIGH_MISSING_PCT = 20.0
MAX_VALUES = 20
_MIN_ABBREVIATION = 3
_SIGNED_ROLES: frozenset[ColumnRole] = frozenset(
    {"quantity", "unit_price", "revenue", "net_revenue", "cost"}
)


def renamed_column(name: str, source_name: str) -> QualityWarning:
    return QualityWarning(
        code="renamed_columns",
        severity="warning",
        column=name,
        count=1,
        values=[source_name[:MAX_TEXT]],
        message="This column's header was blank or repeated, so it was renamed. "
        "The original header is kept.",
    )


def high_missing(column: ColumnProfile) -> QualityWarning | None:
    if column.null_pct <= HIGH_MISSING_PCT:
        return None
    return QualityWarning(
        code="high_missing",
        severity="warning",
        column=column.name,
        count=column.null_count,
        message=f"{column.null_pct:.1f}% of the values are missing.",
        suggestion="fill_missing",
    )


def duplicate_rows(count: int) -> QualityWarning | None:
    if count == 0:
        return None
    return QualityWarning(
        code="duplicate_rows",
        severity="warning",
        count=count,
        message=f"{count} rows are exact copies of an earlier row.",
        suggestion="remove_exact_duplicates",
    )


def negative_values(column: ColumnProfile, values: pd.Series) -> QualityWarning | None:
    if column.numeric is None or column.suggested_role not in _SIGNED_ROLES:
        return None
    negatives = int((values.dropna().astype(float) < 0).sum())
    if negatives == 0:
        return None
    return QualityWarning(
        code="negative_values",
        severity="warning",
        column=column.name,
        count=negatives,
        message=f"{negatives} values are negative, which is unusual for this column.",
    )


def _key(value: str) -> str:
    return " ".join(value.casefold().split()).replace(" and ", " & ")


def _merge_abbreviations(groups: dict[str, list[str]]) -> None:
    for key in [k for k in groups if k.endswith(".")]:
        stem = key[:-1]
        if len(stem) < _MIN_ABBREVIATION:
            continue
        targets = [k for k in groups if k != key and k.startswith(stem)]
        if len(targets) == 1:
            groups[targets[0]].extend(groups.pop(key))


def category_variants(name: str, values: pd.Series) -> QualityWarning | None:
    counts = Counter(str(v) for v in values.dropna())
    groups: dict[str, list[str]] = defaultdict(list)
    for spelling in counts:
        groups[_key(spelling)].append(spelling)
    _merge_abbreviations(groups)
    variants: list[str] = []
    for spellings in groups.values():
        if len(spellings) > 1:
            canonical = max(spellings, key=lambda s: (counts[s], s))
            variants.extend(s for s in spellings if s != canonical)
    if not variants:
        return None
    rows = sum(counts[v] for v in variants)
    return QualityWarning(
        code="category_variants",
        severity="warning",
        column=name,
        count=rows,
        values=sorted(v[:MAX_TEXT] for v in variants)[:MAX_VALUES],
        message=f"{len(variants)} spellings look like variants of other categories ({rows} rows).",
        suggestion="merge_category_variants",
    )
