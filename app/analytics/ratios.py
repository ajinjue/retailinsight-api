"""Ratio columns added by Enrich (PRD 10.8; owner decisions 2026-12-23).

gross_margin_pct and unit_price_calc are ratios: for a group or a period the value is the total of
the numerator divided by the total of the denominator (Σ gross_profit / Σ net_sales, Σ revenue /
Σ quantity), never the average of the row values. The ratio aggregation reads the two columns
the derivation names; this module says which rows each side may use, so Enrich (the row values)
and the tools (the totals) apply the same rule:

- margin: a row counts when its margin and its base are both present; return rows (a negative
  base) count on both sides, so they lower both totals as they should.
- unit price: a row counts when revenue and quantity are present, quantity is not 0 and the two
  do not have opposite signs (the messy demo's negative quantities with a positive sales amount
  are data errors); true returns (both negative) count.

A derivation of a ratio column holds "ratio": {"numerator", "denominator", "rule"} and the
input columns it was read from ("inputs": role -> column), for the left-out row counts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import pandas as pd

RatioRule = Literal["margin", "unit_price"]
RULES: frozenset[str] = frozenset({"margin", "unit_price"})
# Why a row is left out, beyond an empty input: these are counted apart.
ZERO_QUANTITY = "zero_quantity"
OPPOSITE_SIGNS = "opposite_signs"


@dataclass(frozen=True)
class RatioSpec:
    numerator: str
    denominator: str
    rule: RatioRule


def numbers(values: pd.Series) -> pd.Series:
    """Finite floats; anything else (empty, text, infinity) is NaN."""
    found = pd.to_numeric(values, errors="coerce").astype(float)
    return found.where(np.isfinite(found))


def ratio_spec(derivation: Mapping[str, Any] | None) -> RatioSpec | None:
    """The ratio a derived column stands for, or None when it is not a ratio column."""
    if not derivation:
        return None
    spec = derivation.get("ratio")
    if not isinstance(spec, Mapping):
        return None
    numerator, denominator, rule = spec.get("numerator"), spec.get("denominator"), spec.get("rule")
    if not (isinstance(numerator, str) and isinstance(denominator, str) and rule in RULES):
        return None
    return RatioSpec(numerator, denominator, rule)


def unit_price_excluded(revenue: pd.Series, quantity: pd.Series) -> pd.Series:
    """Rows with both values whose quantity is 0 or whose signs are opposite."""
    zero = quantity == 0
    opposite = ((quantity > 0) & (revenue < 0)) | ((quantity < 0) & (revenue > 0))
    return (zero | opposite).fillna(False).astype(bool)


def kept_rows(numerator: pd.Series, denominator: pd.Series, rule: str) -> pd.Series:
    """The rows whose values count on both sides of the ratio."""
    present = numerator.notna() & denominator.notna()
    if rule == "unit_price":
        return present & ~unit_price_excluded(numerator, denominator)
    return present


def ratio_sides(frame: pd.DataFrame, spec: RatioSpec) -> pd.DataFrame:
    """num and den per row, NaN on both sides where the row is left out."""
    num = numbers(frame[spec.numerator])
    den = numbers(frame[spec.denominator])
    kept = kept_rows(num, den, spec.rule)
    return pd.DataFrame({"num": num.where(kept), "den": den.where(kept)}, index=frame.index)


def ratio_value(num_total: float, den_total: float, rule: str) -> float | None:
    """Σ numerator / Σ denominator (in percent for a margin); None when the denominator total
    is not above zero (no sales, or more returned than sold)."""
    if not np.isfinite(den_total) or den_total <= 0 or not np.isfinite(num_total):
        return None
    value = num_total / den_total
    return value * 100 if rule == "margin" else value
