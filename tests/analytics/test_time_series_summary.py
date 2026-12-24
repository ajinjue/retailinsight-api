"""time_series_summary through the registry."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from app.analytics.params import ParameterError
from tests.analytics.helpers import call, manual, sales, small


def series(result: object) -> list[tuple[object, object]]:
    return [(r["period_start"], r["value"]) for r in result.data["rows"]]  # type: ignore[attr-defined]


def test_monthly_series_flags_partial_first_and_last_months() -> None:
    result = call("time_series_summary", small(), metric=sales(), grain="month")
    assert series(result) == [("2024-01-01", 30), ("2024-02-01", 35), ("2024-03-01", 40)]
    assert result.data["summary"] == {
        "mean": 35.0,
        "min": 30,
        "max": 40,
        "min_period": "2024-01-01",
        "max_period": "2024-03-01",
    }
    partial = [(w.start, w.end) for w in result.warnings if w.code == "partial_period"]
    assert partial == [
        (date(2024, 1, 30), date(2024, 1, 31)),
        (date(2024, 3, 1), date(2024, 3, 1)),
    ]
    assert result.chart_spec.type == "line"


def test_weeks_start_on_monday_and_empty_weeks_are_listed() -> None:
    result = call("time_series_summary", small(), metric=sales(), grain="week")
    assert series(result) == [
        ("2024-01-29", 65),
        ("2024-02-05", 0),
        ("2024-02-12", 0),
        ("2024-02-19", 0),
        ("2024-02-26", 40),
    ]
    means = call("time_series_summary", small(), metric=sales("mean"), grain="week")
    assert [v for _, v in series(means)][1:4] == [None, None, None]


def test_quarters_and_days() -> None:
    quarters = call("time_series_summary", small(), metric=sales(), grain="quarter")
    assert series(quarters) == [("2024-01-01", 105)]
    days = call(
        "time_series_summary",
        small(),
        metric=sales(),
        grain="day",
        date_range={"start": "2024-02-28", "end": "2024-03-01"},
    )
    # Feb 28 has no rows (0); Feb 29 has a row without a sale (empty, never 0).
    assert series(days) == [("2024-02-28", 0), ("2024-02-29", None), ("2024-03-01", 40)]


def test_single_partial_period_gives_one_warning() -> None:
    result = call(
        "time_series_summary",
        small(),
        metric=sales(),
        grain="month",
        date_range={"start": "2024-02-10", "end": "2024-02-20"},
    )
    assert series(result) == [("2024-02-01", 0)]
    assert result.status == "empty"
    assert [w.code for w in result.warnings].count("partial_period") == 1
    assert result.data["summary"]["min"] == 0


def test_all_missing_values_give_a_null_summary() -> None:
    frame = pd.DataFrame({"day": [date(2024, 1, 1)], "price": [float("nan")]})
    ctx = manual(frame, {"day": "date", "price": "decimal"})
    result = call(
        "time_series_summary", ctx, metric={"column": "price", "agg": "mean"}, grain="day"
    )
    assert result.data["summary"]["mean"] is None


def test_too_many_periods_are_refused() -> None:
    frame = pd.DataFrame({"day": [date(2020, 1, 1), date(2023, 1, 1)], "units": [1, 2]})
    ctx = manual(frame, {"day": "date", "units": "integer"})
    with pytest.raises(ParameterError, match="coarser grain"):
        call("time_series_summary", ctx, metric={"column": "units", "agg": "sum"}, grain="day")


def test_needs_a_date_column() -> None:
    frame = pd.DataFrame({"units": [1, 2]})
    with pytest.raises(ParameterError, match="which column holds the dates"):
        call(
            "time_series_summary",
            manual(frame, {"units": "integer"}),
            metric={"column": "units", "agg": "sum"},
        )
