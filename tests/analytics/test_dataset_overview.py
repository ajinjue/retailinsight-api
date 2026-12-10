"""dataset_overview, missingness_report and duplicate_report through the registry."""

from __future__ import annotations

import pandas as pd
import pytest

from app.analytics.params import ParameterError
from tests.analytics.helpers import call, from_csv, manual, small

DUPLICATES = "product,units\nMug,1\nTea,2\nMug,3\nMug,1\nTea,2\n"


def test_overview() -> None:
    result = call("dataset_overview", small())
    data = result.data
    assert (data["row_count"], data["column_count"]) == (6, 6)
    assert data["date_coverage"] == {"column": "day", "start": "2024-01-30", "end": "2024-03-01"}
    assert (data["missing_cells"], data["duplicate_rows"]) == (2, 0)
    store = next(c for c in data["columns"] if c["name"] == "store")
    assert store == {
        "name": "store",
        "type": "string",
        "role": "location",
        "needs_confirmation": False,
        "missing": 1,
        "distinct": 3,
    }
    assert result.chart_spec.type == "table"


def test_overview_without_dates_or_rows() -> None:
    empty = manual(pd.DataFrame({"units": pd.Series([], dtype="Int64")}), {"units": "integer"})
    result = call("dataset_overview", empty)
    assert result.data["date_coverage"] is None
    assert (result.status, result.data["duplicate_rows"]) == ("empty", 0)


def test_missingness_most_missing_first() -> None:
    result = call("missingness_report", small())
    assert [(c["column"], c["missing"]) for c in result.data["columns"]][:3] == [
        ("store", 1),
        ("sales", 1),
        ("day", 0),
    ]
    assert result.data["columns"][0]["missing_pct"] == pytest.approx(100 / 6)
    assert result.data["columns_with_missing"] == 2
    assert result.chart_spec.type == "bar"


def test_missingness_of_listed_columns() -> None:
    result = call("missingness_report", small(), columns=["day", "sales", "day"])
    assert [c["column"] for c in result.data["columns"]] == ["sales", "day"]
    with pytest.raises(ParameterError, match="'nope'"):
        call("missingness_report", small(), columns=["nope"])


def test_missingness_without_missing_values_is_a_table() -> None:
    result = call("missingness_report", small(), columns=["day"])
    assert result.chart_spec.type == "table"


def test_duplicates_on_all_columns_and_on_a_subset() -> None:
    ctx = from_csv(DUPLICATES)
    whole = call("duplicate_report", ctx)
    assert whole.data["duplicate_rows"] == 2  # (Mug, 1) and (Tea, 2) repeat
    subset = call("duplicate_report", ctx, subset=["product"])
    assert subset.data["duplicate_rows"] == 3
    assert subset.data["duplicate_pct"] == pytest.approx(60.0)
    assert subset.data["examples"] == [
        {"values": ["Mug"], "occurrences": 3},
        {"values": ["Tea"], "occurrences": 2},
    ]
    assert subset.chart_spec.type == "kpi"


def test_duplicates_none_and_invalid_subset() -> None:
    assert call("duplicate_report", small()).data["examples"] == []
    with pytest.raises(ParameterError, match="'nope'"):
        call("duplicate_report", small(), subset=["nope"])
