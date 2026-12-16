"""top_bottom_n through the registry."""

from __future__ import annotations

import pytest

from app.analytics.params import ParameterError, PeriodOutsideDataError
from tests.analytics.helpers import call, sales, small


def ranked(result: object) -> list[tuple[int, object, object]]:
    return [(r["rank"], r["key"], r["value"]) for r in result.data["rows"]]  # type: ignore[attr-defined]


def test_top_and_bottom() -> None:
    top = call("top_bottom_n", small(), metric=sales(), dimension="product", n=2)
    assert ranked(top) == [(1, "Mug", 80), (2, "Tea", 20)]
    bottom = call(
        "top_bottom_n", small(), metric=sales(), dimension="product", n=1, direction="bottom"
    )
    assert ranked(bottom) == [(1, "Pot", 5)]
    assert top.chart_spec.type == "bar"


def test_missing_categories_are_excluded_and_ties_use_the_name() -> None:
    result = call("top_bottom_n", small(), metric=sales(), dimension="store", n=10)
    assert ranked(result) == [(1, "C", 40), (2, "A", 30), (3, "B", 30)]
    assert result.data["groups"] == 3


def test_empty_result() -> None:
    # A gap inside the data (no rows from Feb 2 to Feb 28): empty, not refused (TD-057).
    result = call(
        "top_bottom_n",
        small(),
        metric=sales(),
        dimension="store",
        date_range={"start": "2024-02-02", "end": "2024-02-28"},
    )
    assert (result.status, result.data["rows"]) == ("empty", [])
    assert any(w.code == "empty_period" for w in result.warnings)


def test_a_period_after_the_data_is_refused() -> None:
    with pytest.raises(PeriodOutsideDataError):
        call(
            "top_bottom_n",
            small(),
            metric=sales(),
            dimension="store",
            date_range={"start": "2030-01-01", "end": "2030-12-31"},
        )


@pytest.mark.parametrize("n", [0, 51])
def test_n_must_be_1_to_50(n: int) -> None:
    with pytest.raises(ParameterError, match="check n"):
        call("top_bottom_n", small(), metric=sales(), dimension="product", n=n)


def test_wrong_type() -> None:
    with pytest.raises(ParameterError, match="cannot be used with sum"):
        call("top_bottom_n", small(), metric=sales(column="store"), dimension="product")
