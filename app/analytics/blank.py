"""The label of a group whose value is missing, in every spelling the app writes.

The presentation layer shows it ("(no category)", French "(non renseigné)"); validate_filters
uses the same spellings to refuse a filter on the label, which no row could match (rows
without a value cannot be selected yet, TD-078). Kept here so analytics never imports the
presentation layer.
"""

from __future__ import annotations

import re

BLANK_LABEL_FR = "(non renseigné)"


def readable_lower(column: str) -> str:
    """store_location -> "store location"."""
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", re.sub(r"[_\-\s]+", " ", column)).strip()
    return words.lower() or column


def blank_label_en(column: str) -> str:
    return f"(no {readable_lower(column)})"


def blank_labels(column: str) -> frozenset[str]:
    """Every spelling of the blank label for this column, case-folded (English and French)."""
    return frozenset({blank_label_en(column).casefold(), BLANK_LABEL_FR.casefold()})
