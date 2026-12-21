"""Rows without a date (fix/undated-rows): included when no period is asked, counted when
left out, on the messy demo file after cleaning (version 2).

Expected values come from plain pandas on the clean demo file and the messy file's raw text,
never from app/analytics (PRD 15.3): the cleaned file is the clean demo's 19,883 rows, 60 of
which lost their date and 199 their category in the messy file.
"""

from __future__ import annotations

import uuid
from datetime import date
from functools import cache
from typing import Any

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import BlankLabelFilterError
from app.db.repositories.datasets import NewDataset, new_dataset_columns
from app.frames.loader import read_parquet_frame
from app.ingestion.csv_reader import read_csv
from app.ingestion.pipeline import to_parquet
from app.profiling import profile_table
from tests.analytics.helpers import ROOT, call, dataset, demo, from_csv, manual
from tests.conftest import make_settings
from tests.test_preparation import _clean_everything

SAMPLE = ROOT / "sample-data"
SALES = {"column": "sales_amount", "agg": "sum"}


@cache
def messy_v2() -> ToolContext:
    profiled = profile_table(
        read_csv((SAMPLE / "demo_retail_messy.csv").read_bytes(), make_settings())
    )
    cleaned = _clean_everything(profiled)
    frame = read_parquet_frame(to_parquet(cleaned))

    columns = new_dataset_columns(
        NewDataset(uuid.uuid4(), uuid.uuid4(), "n", "f", "csv", "o", "p", 1, cleaned.profile)
    )
    return dataset(frame, columns)


@cache
def expected() -> dict[str, Any]:
    clean = pd.read_csv(SAMPLE / "demo_retail_clean.csv", dtype={"transaction_id": str})
    messy = pd.read_csv(SAMPLE / "demo_retail_messy.csv", dtype=str, keep_default_na=False)
    messy = messy.drop_duplicates()
    undated = set(messy.loc[messy["transaction_date"] == "", "transaction_id"])
    blank = set(messy.loc[messy["category"] == "", "transaction_id"])
    ottawa = set(messy.loc[messy["store_location"].str.strip() == "Ottawa", "transaction_id"])
    is_undated = clean["transaction_id"].isin(undated)
    electronics = clean[(clean["category"] == "Electronics") & ~clean["transaction_id"].isin(blank)]
    no_category = clean[clean["transaction_id"].isin(blank)]
    return {
        "rows": len(clean),
        "total": round(float(clean["sales_amount"].sum()), 2),
        "undated": int(is_undated.sum()),
        "undated_total": round(float(clean.loc[is_undated, "sales_amount"].sum()), 2),
        "undated_ottawa": len(undated & ottawa),
        "electronics": (round(float(electronics["sales_amount"].sum()), 2), len(electronics)),
        "no_category": (round(float(no_category["sales_amount"].sum()), 2), len(no_category)),
    }


def undated(result: ToolResult) -> list[tuple[int | None, bool | None]]:
    return [(w.count, w.included) for w in result.warnings if w.code == "undated_rows"]


def test_the_known_answers_are_what_the_owner_saw() -> None:
    want = expected()
    assert (want["rows"], want["total"]) == (19_883, 2_999_853.14)
    assert (want["undated"], want["undated_total"]) == (60, 8_386.03)
    assert want["electronics"] == (860_523.12, 1_836)
    assert want["no_category"] == (30_706.85, 199)


@pytest.mark.parametrize("date_range", [None, {"preset": "full"}])
def test_a_total_without_a_period_includes_rows_without_a_date(date_range: Any) -> None:
    want = expected()
    args: dict[str, Any] = {"metric": SALES}
    if date_range is not None:
        args["date_range"] = date_range
    result = call("aggregate_metric", messy_v2(), **args)
    assert round(result.data["value"], 2) == want["total"]
    assert result.row_count_used == want["rows"]
    assert undated(result) == [(want["undated"], True)]
    assert result.date_range is not None  # the data's dates are still named


def test_groups_include_them_and_keep_the_blank_category() -> None:
    want = expected()
    result = call("group_by_dimension", messy_v2(), metric=SALES, dimension="category", share=False)
    rows = {r["key"]: (round(r["value"], 2), r["rows"]) for r in result.data["rows"]}
    assert rows["Electronics"] == want["electronics"]
    assert rows[None] == want["no_category"]
    assert result.row_count_used == want["rows"]
    assert undated(result) == [(want["undated"], True)]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("top_bottom_n", {"metric": SALES, "dimension": "store_location", "n": 3}),
        ("correlation_check", {"x": "quantity", "y": "sales_amount"}),
        ("outlier_check", {"metric": SALES, "dimension": "store_location"}),
    ],
)
def test_other_tools_without_a_period_include_them(tool: str, arguments: dict[str, Any]) -> None:
    result = call(tool, messy_v2(), **arguments)
    assert undated(result) == [(expected()["undated"], True)]


def test_a_real_period_leaves_them_out_and_counts_them() -> None:
    result = call("aggregate_metric", messy_v2(), metric=SALES, date_range={"preset": "last_month"})
    assert undated(result) == [(expected()["undated"], False)]


def test_the_count_follows_the_filters() -> None:
    result = call(
        "aggregate_metric",
        messy_v2(),
        metric=SALES,
        filters=[{"column": "store_location", "op": "eq", "value": "Ottawa"}],
        date_range={"preset": "last_month"},
    )
    assert undated(result) == [(expected()["undated_ottawa"], False)]


def test_explicit_dates_covering_all_the_data_leave_them_out() -> None:
    whole = call("aggregate_metric", messy_v2(), metric=SALES)
    assert whole.date_range is not None
    start, end = whole.date_range.data_start, whole.date_range.data_end
    result = call(
        "aggregate_metric",
        messy_v2(),
        metric=SALES,
        date_range={"start": start.isoformat(), "end": end.isoformat()},
    )
    want = expected()
    assert result.row_count_used == want["rows"] - want["undated"]
    assert round(result.data["value"], 2) == round(want["total"] - want["undated_total"], 2)
    assert undated(result) == [(want["undated"], False)]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("time_series_summary", {"metric": SALES, "grain": "month"}),
        ("outlier_check", {"metric": SALES, "grain": "day"}),
        (
            "compare_periods",
            {
                "metric": SALES,
                "period_a": {"preset": "last_month"},
                "period_b": {"start": "2026-09-01", "end": "2026-09-30"},
            },
        ),
    ],
)
def test_tools_that_need_dates_leave_them_out_and_warn_once(
    tool: str, arguments: dict[str, Any]
) -> None:
    assert undated(call(tool, messy_v2(), **arguments)) == [(expected()["undated"], False)]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("aggregate_metric", {"metric": SALES}),
        ("group_by_dimension", {"metric": SALES, "dimension": "category"}),
        ("time_series_summary", {"metric": SALES, "grain": "month"}),
        ("aggregate_metric", {"metric": SALES, "date_range": {"preset": "last_month"}}),
    ],
)
def test_data_with_every_date_gets_no_warning(tool: str, arguments: dict[str, Any]) -> None:
    assert undated(call(tool, demo(), **arguments)) == []


@pytest.mark.parametrize(
    "value",
    ["(no category)", "(No Category)", " (non renseigné) ", "(NON RENSEIGNÉ)"],
)
@pytest.mark.parametrize("op", ["eq", "contains"])
def test_a_filter_on_the_blank_label_is_refused(value: str, op: str) -> None:
    with pytest.raises(BlankLabelFilterError) as error:
        call(
            "aggregate_metric",
            messy_v2(),
            metric=SALES,
            filters=[{"column": "category", "op": op, "value": value}],
        )
    assert error.value.column == "category"


def test_a_list_filter_naming_the_label_is_refused() -> None:
    with pytest.raises(BlankLabelFilterError):
        call(
            "aggregate_metric",
            messy_v2(),
            metric=SALES,
            filters=[{"column": "category", "op": "in", "value": ["Electronics", "(no category)"]}],
        )


def test_a_real_value_spelled_like_the_label_filters_normally() -> None:
    ctx = from_csv("day,category,sales\n2026-01-01,(no category),5\n2026-01-02,Toys,7\n")
    result = call(
        "aggregate_metric",
        ctx,
        metric={"column": "sales", "agg": "sum"},
        filters=[{"column": "category", "op": "eq", "value": "(no category)"}],
    )
    assert result.data["value"] == 5


@pytest.mark.parametrize(
    ("op", "value"),
    [("neq", "(no category)"), ("not_in", ["(non renseigné)"])],
)
def test_excluding_the_blank_label_is_answered(op: str, value: Any) -> None:
    """neq and not_in on the label leave out the rows without a category (a missing value never
    matches), which is what the question asks: answered, not refused (code review)."""
    want = expected()
    result = call(
        "aggregate_metric",
        messy_v2(),
        metric=SALES,
        filters=[{"column": "category", "op": op, "value": value}],
    )
    no_category_total, no_category_rows = want["no_category"]
    assert result.row_count_used == want["rows"] - no_category_rows
    assert round(result.data["value"], 2) == round(want["total"] - no_category_total, 2)


def test_per_day_groups_leave_undated_rows_out() -> None:
    """Per day divides by days with rows; rows without a date have no day (code review)."""
    result = call(
        "group_by_dimension",
        messy_v2(),
        metric=SALES,
        dimension="category",
        normalise="per_day",
    )
    assert undated(result) == [(expected()["undated"], False)]
    assert result.row_count_used == expected()["rows"] - expected()["undated"]


# ----- invariants (Hypothesis) -----

_rows = st.lists(
    st.tuples(
        st.one_of(st.none(), st.dates(min_value=date(2026, 1, 1), max_value=date(2026, 3, 31))),
        st.one_of(st.none(), st.sampled_from(["A", "B", "C"])),
        st.integers(min_value=0, max_value=1_000),
    ),
    min_size=1,
    max_size=40,
).filter(lambda rows: any(day is not None for day, _, _ in rows))


def _context(rows: list[tuple[date | None, str | None, int]]) -> ToolContext:
    frame = pd.DataFrame(
        {
            "day": pd.Series([r[0] for r in rows], dtype=object),
            "store": pd.Series([r[1] for r in rows], dtype=object),
            "sales": pd.Series([r[2] for r in rows], dtype="Int64"),
        }
    )
    return manual(frame, {"day": "date", "store": "category", "sales": "integer"})


@settings(deadline=None)
@given(_rows)
def test_without_a_period_every_row_counts_and_groups_add_up(rows: list[Any]) -> None:
    ctx = _context(rows)
    metric = {"column": "sales", "agg": "sum"}
    total = call("aggregate_metric", ctx, metric=metric)
    groups = call("group_by_dimension", ctx, metric=metric, dimension="store", share=False)
    assert total.data["value"] == sum(r[2] for r in rows)
    assert sum(g["value"] for g in groups.data["rows"]) == total.data["value"]
    assert total.row_count_used == len(rows)
    missing = sum(r[0] is None for r in rows)
    assert undated(total) == ([(missing, True)] if missing else [])


@settings(deadline=None)
@given(_rows)
def test_dates_covering_all_the_data_count_only_dated_rows(rows: list[Any]) -> None:
    ctx = _context(rows)
    days = [r[0] for r in rows if r[0] is not None]
    result = call(
        "aggregate_metric",
        ctx,
        metric={"column": "sales", "agg": "sum"},
        date_range={"start": min(days).isoformat(), "end": max(days).isoformat()},
    )
    assert result.row_count_used == len(days)
    assert result.data["value"] == sum(r[2] for r in rows if r[0] is not None)
    missing = len(rows) - len(days)
    assert undated(result) == ([(missing, False)] if missing else [])
