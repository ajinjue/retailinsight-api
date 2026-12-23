"""add_value_bands (PRD 10.8; owner decisions 2026-12-23): Low, Medium and High.

With limits a < b: Low is up to and including a, Medium is above a and up to and including b,
High is above b. By default the limits make three equal-sized groups: the values at a third
and two thirds of the sorted values (pandas quantile, interpolation "lower", so each limit is a
value of the column); rows with the same value stay in the same band, so the counts can
differ a little and the preview shows them. The user may give their own two limits instead.
An empty value gets an empty band. Stored labels are locale-free ("Low", "Medium", "High").
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

from app.analytics.ratios import numbers

BANDS = ("Low", "Medium", "High")
OUTPUT = "band"  # the step's name for its column; stored as "<column>_band"


@dataclass(frozen=True)
class Limits:
    low: float  # a: Low is up to and including a
    high: float  # b: High is above b


def equal_limits(values: pd.Series) -> Limits | None:
    """The limits of three equal-sized groups, or None when the values cannot make three
    groups (too few different values)."""
    present = numbers(values).dropna()
    if present.empty:
        return None
    low, high = (float(v) for v in present.quantile([1 / 3, 2 / 3], interpolation="lower"))
    top = float(present.max())
    if not low < high < top:
        return None
    return Limits(low, high)


def valid_limits(low: float, high: float) -> bool:
    return math.isfinite(low) and math.isfinite(high) and low < high


def bands(values: pd.Series, limits: Limits) -> pd.Series:
    """Each row's band (None when the value is empty)."""
    found = numbers(values)
    labels = pd.Series(None, index=values.index, dtype=object)
    labels[found <= limits.low] = BANDS[0]
    labels[(found > limits.low) & (found <= limits.high)] = BANDS[1]
    labels[found > limits.high] = BANDS[2]
    return labels


def band_counts(labels: pd.Series) -> dict[str, int]:
    return {band: int((labels == band).sum()) for band in BANDS}
