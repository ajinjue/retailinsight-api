"""outlier_check through the registry."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from app.analytics.params import ParameterError
from tests.analytics.helpers import call, manual, small

UNITS = {"column": "units", "agg": "sum"}


def test_iqr_flags_a_high_category() -> None:
    frame = pd.DataFrame({"shop": list("abcde"), "units": [10, 11, 12, 13, 100]})
    result = call(
        "outlier_check",
        manual(frame, {"shop": "category", "units": "integer"}),
        metric=UNITS,
        dimension="shop",
    )
    assert result.data["bounds"] == {
        "q1": 11.0,
        "q3": 13.0,
        "iqr": 2.0,
        "lower": 8.0,
        "upper": 16.0,
    }
    assert result.data["k"] == 1.5
    assert [(r["key"], r["value"], r["direction"]) for r in result.data["flagged"]] == [
        ("e", 100, "high")
    ]
    assert result.data["values_checked"] == 5
    assert result.chart_spec.type == "bar"


def test_iqr_flags_low_days() -> None:
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(8)]
    frame = pd.DataFrame({"day": days, "units": [50, 52, 49, 51, 50, 1, 53, 50]})
    ctx = manual(frame, {"day": "date", "units": "integer"})
    result = call("outlier_check", ctx, metric=UNITS, grain="day")
    assert [(r["key"], r["direction"]) for r in result.data["flagged"]] == [("2024-01-06", "low")]
    assert result.chart_spec.type == "line"


def test_too_few_values_flag_nothing() -> None:
    result = call("outlier_check", small(), metric=UNITS, dimension="store")
    assert result.data["flagged"] == []
    assert result.data["bounds"] is None
    assert [w.count for w in result.warnings if w.code == "too_few_values"] == [3]


def test_grain_or_dimension_exactly() -> None:
    for extra in ({}, {"grain": "day", "dimension": "store"}):
        with pytest.raises(ParameterError, match="Invalid parameters: check"):
            call("outlier_check", small(), metric=UNITS, **extra)


def test_many_values_are_truncated() -> None:
    frame = pd.DataFrame({"code": [f"c{i:04d}" for i in range(1_002)], "units": range(1_002)})
    ctx = manual(frame, {"code": "string", "units": "integer"})
    result = call("outlier_check", ctx, metric=UNITS, dimension="code")
    assert len(result.data["values"]) == 1_000
    assert result.data["values_checked"] == 1_002
    assert result.chart_spec.type == "table"
