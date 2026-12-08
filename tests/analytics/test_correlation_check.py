"""correlation_check through the registry."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from app.analytics.params import ParameterError
from tests.analytics.helpers import call, manual, small

TWELVE = list(range(1, 13))


def ctx_of(x: list[float], y: list[float]):  # type: ignore[no-untyped-def]
    return manual(pd.DataFrame({"x": x, "y": y}), {"x": "decimal", "y": "decimal"})


@pytest.mark.parametrize(
    ("y", "method", "coefficient"),
    [
        ([2.0 * v for v in TWELVE], "pearson", 1.0),
        ([-v for v in TWELVE], "pearson", -1.0),
        ([float(v**3) for v in TWELVE], "spearman", 1.0),  # monotonic, not linear
    ],
)
def test_coefficient_n_and_caveat(y: list[float], method: str, coefficient: float) -> None:
    result = call("correlation_check", ctx_of(TWELVE, y), x="x", y="y", method=method)
    assert result.data["coefficient"] == pytest.approx(coefficient)
    assert result.data["n"] == 12
    assert len(result.data["points"]) == 12
    assert "not_causation" in [w.code for w in result.warnings]
    assert result.chart_spec.type == "scatter"
    assert (result.chart_spec.x, result.chart_spec.y) == ("x", "y")


def test_spearman_uses_average_ranks_for_ties() -> None:
    x = [1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    y = [1, 3, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12]
    result = call("correlation_check", ctx_of(x, y), x="x", y="y", method="spearman")
    ranks_x = pd.Series(x, dtype=float).rank()
    ranks_y = pd.Series(y, dtype=float).rank()
    assert result.data["coefficient"] == pytest.approx(ranks_x.corr(ranks_y))


def test_missing_nan_and_infinite_values_are_left_out() -> None:
    x = [*map(float, TWELVE), math.nan, math.inf]
    y = [*map(float, TWELVE), 1.0, 2.0]
    result = call("correlation_check", ctx_of(x, y), x="x", y="y")
    assert result.data["n"] == 12


def test_constant_column_gives_null_with_a_warning() -> None:
    result = call("correlation_check", ctx_of(TWELVE, [5.0] * 12), x="x", y="y")
    assert result.data["coefficient"] is None
    assert [w.column for w in result.warnings if w.code == "constant_values"] == ["y"]


def test_fewer_than_ten_rows_are_refused() -> None:
    with pytest.raises(ParameterError, match="at least 10"):
        call("correlation_check", small(), x="sales", y="units")


def test_numeric_columns_only() -> None:
    with pytest.raises(ParameterError, match="'product' is category"):
        call("correlation_check", small(), x="product", y="units")
