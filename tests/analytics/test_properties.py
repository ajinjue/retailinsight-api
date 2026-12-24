"""Hypothesis properties of the tools (tests/CLAUDE.md).

- group totals add up to the aggregate total;
- top_bottom_n returns at most n rows, sorted;
- compare_periods is antisymmetric when the periods are swapped;
- no tool result contains NaN or infinity.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.analytics.params import ParameterError, PeriodOutsideDataError
from app.analytics.registry import run_tool
from app.analytics.tools.compare_periods import SAME_DATA, SAME_PERIODS
from tests.analytics.helpers import call, manual, no_nan

START = date(2024, 1, 1)
# Each example runs whole tools on pandas (several per example in the NaN check), so timing
# varies with machine load and coverage; Hypothesis' 200 ms per-example deadline is off.
TOOL_TIMING = settings(deadline=None)
_STORES = st.one_of(st.none(), st.sampled_from(["A", "B", "C", "D"]))
_AMOUNTS = st.one_of(
    st.none(),
    st.floats(-1e6, 1e6, allow_nan=False, allow_infinity=False),
    st.sampled_from([math.nan, math.inf, -math.inf]),
)
_ROW = st.tuples(st.integers(0, 90), _STORES, _AMOUNTS, st.integers(0, 20))


def frame_of(rows: list[tuple[int, str | None, float | None, int]]) -> Any:
    frame = pd.DataFrame(
        {
            "day": [START + timedelta(days=r[0]) for r in rows],
            "store": pd.array([r[1] for r in rows], dtype="string"),
            "amount": pd.array([r[2] for r in rows], dtype="float64"),
            "units": pd.array([r[3] for r in rows], dtype="Int64"),
        }
    )
    types = {"day": "date", "store": "category", "amount": "decimal", "units": "integer"}
    return manual(frame, types)


AMOUNT = {"column": "amount", "agg": "sum"}
UNITS = {"column": "units", "agg": "sum"}


@TOOL_TIMING
@given(rows=st.lists(_ROW, min_size=1, max_size=40), metric=st.sampled_from([AMOUNT, UNITS]))
def test_group_totals_add_up_to_the_total(rows: list[Any], metric: dict[str, str]) -> None:
    ctx = frame_of(rows)
    groups = call("group_by_dimension", ctx, metric=metric, dimension="store")
    total = call("aggregate_metric", ctx, metric=metric).data["value"]
    values = [r["value"] for r in groups.data["rows"] if r["value"] is not None]
    # Rows without a value are not used: a group (or the total) with none of them is empty.
    if total is None:
        assert values == []
    else:
        assert sum(values) == pytest.approx(total, abs=1e-6)
    present = sum(1 for r in rows if metric is UNITS or _finite(r[2]))
    assert sum(r["rows"] for r in groups.data["rows"]) == groups.row_count_used == present


def _finite(amount: float | None) -> bool:
    return amount is not None and math.isfinite(amount)


@TOOL_TIMING
@given(
    rows=st.lists(_ROW, min_size=1, max_size=40),
    n=st.integers(1, 50),
    direction=st.sampled_from(["top", "bottom"]),
)
def test_top_bottom_n_is_at_most_n_rows_in_order(rows: list[Any], n: int, direction: str) -> None:
    result = call(
        "top_bottom_n", frame_of(rows), metric=AMOUNT, dimension="store", n=n, direction=direction
    )
    values = [r["value"] for r in result.data["rows"]]
    assert len(values) <= n
    assert values == sorted(values, reverse=direction == "top")
    assert [r["rank"] for r in result.data["rows"]] == list(range(1, len(values) + 1))


_PERIOD = st.tuples(st.integers(0, 90), st.integers(0, 30)).map(
    lambda p: {
        "start": (START + timedelta(days=p[0])).isoformat(),
        "end": (START + timedelta(days=p[0] + p[1])).isoformat(),
    }
)


@TOOL_TIMING
@given(
    rows=st.lists(_ROW, min_size=1, max_size=40),
    a=_PERIOD,
    b=_PERIOD,
    dimension=st.sampled_from([None, "store"]),
)
def test_compare_periods_is_antisymmetric(
    rows: list[Any], a: dict[str, str], b: dict[str, str], dimension: str | None
) -> None:
    ctx = frame_of(rows)
    extra = {"dimension": dimension} if dimension else {}
    try:
        forward = call("compare_periods", ctx, metric=UNITS, period_a=a, period_b=b, **extra).data
    except PeriodOutsideDataError as exc:  # a period wholly outside the data: refused both ways
        with pytest.raises(PeriodOutsideDataError) as backward_exc:
            call("compare_periods", ctx, metric=UNITS, period_a=b, period_b=a, **extra)
        assert set(backward_exc.value.periods) == set(exc.periods)
        return
    except ParameterError as exc:  # the two periods resolve to the same dates: refused both ways
        assert exc.message in (SAME_PERIODS, SAME_DATA)
        with pytest.raises(ParameterError):
            call("compare_periods", ctx, metric=UNITS, period_a=b, period_b=a, **extra)
        return
    backward = call("compare_periods", ctx, metric=UNITS, period_a=b, period_b=a, **extra).data
    assert forward["change"] == -backward["change"]
    if dimension:
        mirrored = {r["key"]: r["change"] for r in backward["rows"]}
        assert {r["key"]: -r["change"] for r in forward["rows"]} == mirrored


_CALLS: list[tuple[str, dict[str, Any]]] = [
    ("dataset_overview", {}),
    ("missingness_report", {}),
    ("duplicate_report", {}),
    ("aggregate_metric", {"metric": {"column": "amount", "agg": "mean"}}),
    ("group_by_dimension", {"metric": AMOUNT, "dimension": "store", "normalise": "per_day"}),
    ("top_bottom_n", {"metric": {"column": "amount", "agg": "median"}, "dimension": "store"}),
    ("time_series_summary", {"metric": {"column": "amount", "agg": "mean"}, "grain": "week"}),
    (
        "compare_periods",
        {
            "metric": {"column": "amount", "agg": "max"},
            "period_a": {"preset": "last_30_days"},
            "period_b": {"preset": "last_month"},
            "dimension": "store",
        },
    ),
    ("outlier_check", {"metric": AMOUNT, "grain": "day"}),
    ("outlier_check", {"metric": AMOUNT, "dimension": "store"}),
]


@TOOL_TIMING
@given(rows=st.lists(_ROW, min_size=1, max_size=40))
def test_no_result_contains_nan_or_infinity(rows: list[Any]) -> None:
    ctx = frame_of(rows)
    for name, arguments in _CALLS:
        try:
            result = call(name, ctx, **arguments)  # call() also parses the JSON strictly
        except PeriodOutsideDataError:
            # Data on few days: last_month can lie wholly before the first date (TD-057).
            assert name == "compare_periods"
            continue
        except ParameterError as exc:
            # A few rows can make two different presets clip to the same dates: compare_periods
            # then refuses rather than compare a period with itself.
            assert name == "compare_periods" and exc.message in (SAME_PERIODS, SAME_DATA)
            continue
        assert no_nan(result.data), name


@TOOL_TIMING
@given(
    rows=st.lists(_ROW, min_size=10, max_size=40), method=st.sampled_from(["pearson", "spearman"])
)
def test_correlation_is_finite_or_null(rows: list[Any], method: str) -> None:
    try:
        result = run_tool(
            "correlation_check", {"x": "amount", "y": "units", "method": method}, frame_of(rows)
        )
    except ParameterError as exc:  # fewer than 10 usable rows is refused
        assert "at least 10" in str(exc)
        return
    coefficient = result.data["coefficient"]
    assert coefficient is None or -1 - 1e-9 <= coefficient <= 1 + 1e-9
