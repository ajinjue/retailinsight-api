"""Column names from untrusted headers: cleaned, never blank and unique.

Blank headers become column_{position} (1-based); a repeated name (compared case-insensitively)
becomes name_2, name_3 and so on, skipping any name that is already a real header. The
original header is kept as the column's source_name.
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
    """Generated names never take a real header's name.

    Every real header first keeps its own name (its first occurrence, if repeated), so all real
    names are reserved before any suffix is chosen: ["a", "a", "a_2"] becomes a, a_3, a_2.
    Repeats are then suffixed, and blank headers get column_N last.
    """
    cleaned = [_clean(header) for header in headers]
    names: list[str] = [""] * len(headers)
    taken: set[str] = set()
    for position, name in enumerate(cleaned):
        if name and name.casefold() not in taken:
            names[position] = name
            taken.add(name.casefold())
    generated = [p for p, c in enumerate(cleaned) if c and not names[p]] + [
        p for p, c in enumerate(cleaned) if not c
    ]
    for position in generated:
        base = cleaned[position] or f"column_{position + 1}"
        names[position] = _unique(base, taken)
        taken.add(names[position].casefold())
    renamed = [p for p, header in enumerate(headers) if names[p] != header.strip()]
    sources = [header[:MAX_SOURCE_NAME] for header in headers]
    return ColumnNames(names=names, source_names=sources, renamed=renamed)
