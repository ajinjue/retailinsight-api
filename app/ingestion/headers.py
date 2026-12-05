"""Column names from untrusted headers: cleaned, never blank and unique.

Blank headers become column_{position} (1-based); a repeated name (compared case-insensitively)
becomes name_2, name_3 and so on. The original header is kept as the column's source_name.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

MAX_COLUMN_NAME = 100
MAX_SOURCE_NAME = 200
# Control (Cc) and invisible format (Cf: zero-width, bidi overrides, BOM) characters.
_INVISIBLE = frozenset({"Cc", "Cf"})


@dataclass(frozen=True)
class ColumnNames:
    names: list[str]
    source_names: list[str]
    # Positions (0-based) whose name differs from the trimmed header.
    renamed: list[int]


def _clean(header: str) -> str:
    text = "".join(ch for ch in header if unicodedata.category(ch) not in _INVISIBLE)
    return text.strip()[:MAX_COLUMN_NAME].strip()


def _unique(base: str, taken: set[str]) -> str:
    if base.casefold() not in taken:
        return base
    suffix = 2
    while f"{base}_{suffix}".casefold() in taken:
        suffix += 1
    return f"{base}_{suffix}"


def column_names(headers: list[str]) -> ColumnNames:
    """Real headers are named first, so a generated column_N never displaces one of them."""
    cleaned = [_clean(header) for header in headers]
    names: list[str] = [""] * len(headers)
    taken: set[str] = set()
    named_first = [p for p, c in enumerate(cleaned) if c] + [
        p for p, c in enumerate(cleaned) if not c
    ]
    for position in named_first:
        base = cleaned[position] or f"column_{position + 1}"
        names[position] = _unique(base, taken)
        taken.add(names[position].casefold())
    renamed = [p for p, header in enumerate(headers) if names[p] != header.strip()]
    sources = [header[:MAX_SOURCE_NAME] for header in headers]
    return ColumnNames(names=names, source_names=sources, renamed=renamed)
