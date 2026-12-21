"""Column role suggestions (PRD FR-11): rules on the column name and inferred type.

Each suggestion carries a confidence in [0, 1]; below CONFIRM_BELOW the frontend asks the user
to confirm the role before analyses rely on it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.datasets import CONFIRM_BELOW, ColumnRole, InferredType

_NUMERIC_TYPES = frozenset({"integer", "decimal"})
_DATE_TOKENS = frozenset({"date", "day", "time", "datetime", "timestamp", "period", "month"})
_ID_TOKENS = frozenset({"id", "code", "sku", "number", "no", "ref", "key", "uuid", "num"})

# Numeric roles, checked in order: (tokens, role, confidence).
_NUMERIC_RULES: tuple[tuple[frozenset[str], ColumnRole, float], ...] = (
    (frozenset({"profit"}), "profit", 0.9),
    (frozenset({"margin"}), "margin", 0.9),
    (frozenset({"discount", "promo", "markdown", "rebate"}), "discount", 0.9),
    (frozenset({"cost", "cogs"}), "cost", 0.9),
    (frozenset({"price"}), "unit_price", 0.9),
    (frozenset({"qty", "quantity", "units", "volume"}), "quantity", 0.9),
    (frozenset({"sales", "revenue", "turnover"}), "revenue", 0.9),
    (frozenset({"amount", "total", "value", "gross"}), "revenue", 0.6),
)
# Text roles, checked in order.
_TEXT_RULES: tuple[tuple[frozenset[str], ColumnRole, float], ...] = (
    (frozenset({"product", "item", "article"}), "product", 0.85),
    (
        frozenset({"category", "department", "segment", "subcategory", "family", "class"}),
        "category",
        0.85,
    ),
    (frozenset({"channel", "platform", "medium"}), "channel", 0.85),
    (
        frozenset(
            {"store", "location", "city", "region", "branch", "country", "province", "outlet"}
            | {"shop", "site", "area", "state"}
        ),
        "location",
        0.85,
    ),
)
_NET_TOKENS = frozenset({"net"})
_REVENUE_TOKENS = frozenset({"sales", "revenue", "amount", "turnover", "total"})


@dataclass(frozen=True)
class RoleSuggestion:
    role: ColumnRole
    confidence: float

    @property
    def needs_confirmation(self) -> bool:
        return self.confidence < CONFIRM_BELOW


def tokens(name: str) -> set[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return {t for t in re.split(r"[^0-9a-z]+", spaced.casefold()) if t}


def _numeric_role(words: set[str], inferred: InferredType) -> RoleSuggestion:
    if words & _NET_TOKENS and words & _REVENUE_TOKENS:
        return RoleSuggestion("net_revenue", 0.9)
    for keys, role, confidence in _NUMERIC_RULES:
        if words & keys:
            if role == "quantity" and inferred != "integer":
                confidence = 0.75
            return RoleSuggestion(role, confidence)
    if words & _ID_TOKENS and inferred == "integer":
        return RoleSuggestion("identifier", 0.7)
    return RoleSuggestion("other", 0.4)


def _text_role(words: set[str], inferred: InferredType, distinct_share: float) -> RoleSuggestion:
    if words & _ID_TOKENS:
        return RoleSuggestion("identifier", 0.85)
    for keys, role, confidence in _TEXT_RULES:
        if words & keys:
            return RoleSuggestion(role, confidence)
    if words & _DATE_TOKENS:
        return RoleSuggestion("date", 0.5)
    if inferred == "string" and distinct_share >= 0.95:
        return RoleSuggestion("identifier", 0.6)
    if inferred in ("category", "boolean"):
        return RoleSuggestion("attribute", 0.6)
    return RoleSuggestion("other", 0.4)


def suggest_role(
    name: str, inferred: InferredType, *, distinct_share: float, numeric_text: bool = False
) -> RoleSuggestion:
    """The most likely role for a column; numeric_text marks text that is mostly numbers."""
    words = tokens(name)
    if inferred in ("date", "datetime"):
        return RoleSuggestion("date", 0.95 if words & _DATE_TOKENS else 0.8)
    if inferred in _NUMERIC_TYPES:
        return _numeric_role(words, inferred)
    if numeric_text:
        numeric = _numeric_role(words, "decimal")
        if numeric.role != "other":
            return RoleSuggestion(numeric.role, min(numeric.confidence, 0.6))
    return _text_role(words, inferred, distinct_share)


# Roles that need a number column, and the date role, which needs a date column; every other
# role describes text and fits any type (TD-034).
NUMERIC_ROLES: frozenset[ColumnRole] = frozenset(
    {"revenue", "net_revenue", "quantity", "unit_price", "discount", "cost", "profit", "margin"}
)
_DATE_TYPES = frozenset({"date", "datetime"})


def role_fits_type(role: ColumnRole, inferred: str) -> bool:
    """Whether a column of this inferred type may hold this role."""
    if role in NUMERIC_ROLES:
        return inferred in _NUMERIC_TYPES
    if role == "date":
        return inferred in _DATE_TYPES
    return True
