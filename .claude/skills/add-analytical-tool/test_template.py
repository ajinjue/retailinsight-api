# Template for a tool test (copied from tests/analytics/test_aggregate_metric.py).
# Cover: normal case, empty result, invalid column, wrong type, boundary dates; add the
# tool's invariants to tests/analytics/test_properties.py.
"""aggregate_metric through the registry."""

from __future__ import annotations

from datetime import date

import pytest

from app.analytics.params import ParameterError
from tests.analytics.helpers import NOW, call, sales, small


@pytest.mark.parametrize(
    ("metric", "value"),
    [
        (sales("sum"), 105),
        (sales("mean"), 21.0),
        (sales("count"), 5),  # the missing sale is not counted
        ({"column": "product", "agg": "count_distinct"}, 3),
        ({"column": "units", "agg": "median"}, 2.0),
        ({"column": "day", "agg": "min"}, "2024-01-30"),
        (sales("max"), 40),
    ],
)
def test_aggregations(metric: dict[str, str], value: object) -> None:
    result = call("aggregate_metric", small(), metric=metric)
    assert result.data == {"value": value}
    assert result.row_count_used == 6
    assert result.status == "ok"
    assert result.chart_spec.type == "kpi"


def test_contract_fields() -> None:
    result = call("aggregate_metric", small(), metric=sales())
    assert result.unit == "currency"
    assert result.executed_at == NOW
    assert result.duration_ms >= 0
    assert result.date_range is not None and result.anchor_date == date(2024, 3, 1)
    assert result.metric is not None and result.metric.column == "sales"
    assert call("aggregate_metric", small(), metric=sales("count")).unit == "count"


def test_date_range_and_filters() -> None:
    month = call("aggregate_metric", small(), metric=sales(), date_range={"preset": "last_month"})
    assert (month.data, month.row_count_used) == ({"value": 35}, 3)
    assert (month.date_range.start, month.date_range.end) == (date(2024, 2, 1), date(2024, 2, 29))
    online = call(
        "aggregate_metric",
        small(),
        metric=sales(),
        filters=[{"column": "channel", "op": "eq", "value": " online "}],
    )
    assert online.data == {"value": 45}
    assert online.filters[0].value == " online "  # the request is echoed as given


def test_empty_result() -> None:
    nothing = [{"column": "product", "op": "eq", "value": "Kettle"}]
    total = call("aggregate_metric", small(), metric=sales(), filters=nothing)
    assert (total.status, total.data, total.row_count_used) == ("empty", {"value": 0}, 0)
    mean = call("aggregate_metric", small(), metric=sales("mean"), filters=nothing)
    assert mean.data == {"value": None}


def test_boundary_dates_are_inclusive() -> None:
    leap_day = {"start": "2024-02-29", "end": "2024-03-01"}
    result = call("aggregate_metric", small(), metric=sales(), date_range=leap_day)
    assert (result.data, result.row_count_used) == ({"value": 40}, 2)


@pytest.mark.parametrize(
    ("metric", "fragment"),
    [
        ({"column": "nope", "agg": "sum"}, "'nope' is not in this dataset"),
        ({"column": "product", "agg": "sum"}, "'product' is category"),
    ],
)
def test_invalid_column_or_type(metric: dict[str, str], fragment: str) -> None:
    with pytest.raises(ParameterError, match=fragment):
        call("aggregate_metric", small(), metric=metric)
