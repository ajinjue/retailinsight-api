"""Column statistics (PRD FR-09): counts, missing values, numeric, categorical and date summaries.

Numeric std is the sample standard deviation (ddof=1); statistics are rounded to 6 decimal
places and sums to 2, as in tests/fixtures/expected_profile_*.json. Top values break ties
alphabetically.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.profiling.jsonsafe import MAX_TEXT, to_json_value
from app.profiling.types import TypedColumn
from app.schemas.datasets import (
    CategoricalSummary,
    CellValue,
    DateRange,
    NumericSummary,
    TopValue,
)

TOP_VALUES = 10
SAMPLE_VALUES = 5
PLACES = 6


def _round(value: Any, places: int = PLACES) -> float | None:
    result = to_json_value(value)
    return round(float(result), places) if isinstance(result, int | float) else None


def numeric_summary(values: pd.Series) -> NumericSummary:
    numbers = values.dropna().astype(float)
    count = len(numbers)
    if count == 0:
        return NumericSummary(count=0, mean=None, median=None, min=None, max=None, std=None, sum=0)
    # Values near the float limit can overflow (std of 1e308); the result is then null.
    with np.errstate(over="ignore", invalid="ignore"):
        return _numeric_values(numbers, count)


def _numeric_values(numbers: pd.Series, count: int) -> NumericSummary:
    return NumericSummary(
        count=count,
        mean=_round(numbers.mean()),
        median=_round(numbers.median()),
        min=_round(numbers.min()),
        max=_round(numbers.max()),
        std=_round(numbers.std(ddof=1)) if count > 1 else 0.0,
        sum=_round(numbers.sum(), 2),
    )


def categorical_summary(values: pd.Series) -> CategoricalSummary:
    counts = values.dropna().value_counts()
    ordered = sorted(counts.items(), key=lambda item: (-int(item[1]), str(item[0])))
    return CategoricalSummary(
        unique_count=len(counts),
        top_values=[
            TopValue(value=to_json_value(v, max_text=MAX_TEXT), count=int(c))
            for v, c in ordered[:TOP_VALUES]
        ],
    )


def date_range(column: TypedColumn) -> DateRange | None:
    present = column.values.dropna()
    if present.empty:
        return None
    low, high = to_json_value(present.min()), to_json_value(present.max())
    return DateRange(min=str(low), max=str(high))


def sample_values(values: pd.Series) -> list[CellValue]:
    present = values.dropna()
    samples: list[CellValue] = []
    seen: set[Any] = set()
    for value in present:
        key = to_json_value(value, max_text=MAX_TEXT)
        if key in seen:
            continue
        seen.add(key)
        samples.append(key)
        if len(samples) >= SAMPLE_VALUES:
            break
    return samples
