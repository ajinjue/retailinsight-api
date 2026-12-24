"""group_by_dimension through the registry."""

from __future__ import annotations

import pandas as pd
import pytest

from app.analytics.params import ParameterError
from tests.analytics.helpers import call, manual, sales, small


def pairs(result: object) -> list[tuple[object, object]]:
    return [(r["key"], r["value"]) for r in result.data["rows"]]  # type: ignore[attr-defined]


def test_groups_are_ranked_and_missing_keys_form_a_group() -> None:
    result = call("group_by_dimension", small(), metric=sales(), dimension="store")
    assert pairs(result) == [("C", 40), ("A", 30), ("B", 30), (None, 5)]
    assert [r["rows"] for r in result.data["rows"]] == [1, 2, 1, 1]  # B's Feb 29 has no sale
    assert sum(v for _, v in pairs(result)) == 105
    assert result.data["rows"][0]["share_pct"] == pytest.approx(40 * 100 / 105)
    missing = [w for w in result.warnings if w.code == "missing_values"]
    assert (missing[0].column, missing[0].count) == ("store", 1)
    assert result.chart_spec.type == "bar" and result.chart_spec.sorted


def test_ascending_sort() -> None:
    result = call("group_by_dimension", small(), metric=sales(), dimension="store", sort="asc")
    assert pairs(result) == [(None, 5), ("A", 30), ("B", 30), ("C", 40)]


def test_per_day_divides_by_each_groups_distinct_days() -> None:
    result = call(
        "group_by_dimension", small(), metric=sales(), dimension="store", normalise="per_day"
    )
    assert pairs(result) == [("C", 40.0), ("A", 15.0), ("B", 15.0), (None, 5.0)]
    assert [r["days"] for r in result.data["rows"]] == [1, 2, 2, 1]


def test_per_day_needs_an_additive_aggregation() -> None:
    with pytest.raises(ParameterError, match="per_day needs sum or count"):
        call(
            "group_by_dimension",
            small(),
            metric=sales("mean"),
            dimension="store",
            normalise="per_day",
        )


def test_share_requested_with_few_groups_is_a_donut() -> None:
    result = call("group_by_dimension", small(), metric=sales(), dimension="channel", share=True)
    assert result.chart_spec.type == "donut"
    assert sum(r["share_pct"] for r in result.data["rows"]) == pytest.approx(100)


def test_non_additive_metric_has_no_share() -> None:
    result = call("group_by_dimension", small(), metric=sales("mean"), dimension="channel")
    assert all(r.get("share_pct") is None for r in result.data["rows"])


def test_empty_result() -> None:
    result = call(
        "group_by_dimension",
        small(),
        metric=sales(),
        dimension="store",
        filters=[{"column": "product", "op": "eq", "value": "Kettle"}],
    )
    assert (result.status, result.data["rows"], result.chart_spec.type) == ("empty", [], "table")


def test_many_groups_are_a_truncated_table() -> None:
    frame = pd.DataFrame({"code": [f"c{i:04d}" for i in range(1_005)], "value": range(1_005)})
    ctx = manual(frame, {"code": "string", "value": "integer"})
    result = call(
        "group_by_dimension", ctx, metric={"column": "value", "agg": "sum"}, dimension="code"
    )
    assert len(result.data["rows"]) == 1_000
    assert result.data["groups"] == 1_005
    assert result.chart_spec.type == "table"
    assert [w.count for w in result.warnings if w.code == "truncated"] == [1_005]


@pytest.mark.parametrize(
    ("dimension", "fragment"),
    [("nope", "not in this dataset"), ("price", "cannot be used to group")],
)
def test_invalid_dimension(dimension: str, fragment: str) -> None:
    frame = pd.DataFrame({"price": [1.5, 2.5], "units": [1, 2]})
    ctx = manual(frame, {"price": "decimal", "units": "integer"})
    with pytest.raises(ParameterError, match=fragment):
        call(
            "group_by_dimension",
            ctx,
            metric={"column": "units", "agg": "sum"},
            dimension=dimension,
        )
