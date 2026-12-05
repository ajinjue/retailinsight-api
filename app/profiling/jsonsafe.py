"""JSON-safe cell values: NaN and infinite values become null, numpy scalars plain Python."""

from __future__ import annotations

import math
from datetime import date, datetime, time
from typing import Any

import numpy as np
import pandas as pd

from app.schemas.datasets import CellValue

MAX_TEXT = 100


def to_json_value(value: Any, *, max_text: int | None = None) -> CellValue:
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, bool | int):
        return value
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    text = value.isoformat() if isinstance(value, datetime | date | time) else str(value)
    return text[:max_text] if max_text is not None else text
