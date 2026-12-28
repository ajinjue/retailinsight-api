"""Compute eval/answer_key.json independently of the application code.

This script is the ground truth the analytical tools are tested against, so it must never import
anything from app/. It re-implements the PRD 10.2-10.5 semantics with plain pandas and NumPy.

Relative periods are the real calendar (owner decision 2026-12-28): presets count back from the
day each item is asked on (TODAY, eval/clock.py's EVAL_TODAY, unless ITEM_TODAY names another
day), never from the last date in the data: last_month and last_quarter are the previous full
month or quarter, month_to_date and year_to_date end on that day, and the last N days end on it.
The periods are then clipped to the data.

The enrichment items (E02 to E05, E08) run on the demo enriched as Enrich makes it for Canada,
Ontario: the derived columns are computed here with plain pandas and the holidays package.
Money columns: net_sales = sales_amount - discount_amount, gross_profit = net_sales -
cost_amount, gross_margin_pct = gross_profit / net_sales * 100 per row. A ratio column aggregates
with agg "ratio" as sum(numerator) / sum(denominator) * 100 per group, never as the mean of
row percentages.

Usage:
    uv run python scripts/compute_answer_key.py           # write eval/answer_key.json
    uv run python scripts/compute_answer_key.py --check   # exit 1 if the committed key differs
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

import holidays
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATASET = "sample-data/demo_retail_clean.csv"
KEY_PATH = ROOT / "eval" / "answer_key.json"

TEXT_COLUMNS = (
    "category",
    "product_name",
    "product_id",
    "sales_channel",
    "store_location",
    "payment_method",
    "transaction_id",
)
DATE_COLUMN = "transaction_date"
ADDITIVE_AGGS = ("sum", "count")
GRAIN_FREQ = {"day": "D", "week": "W-MON", "month": "MS", "quarter": "QS-JAN"}

Json = dict[str, Any]

# The evaluation's day (eval/clock.py EVAL_TODAY; a test checks the two are equal), and the
# items asked on another day (eval/questions.yaml "today").
TODAY = date(2026, 12, 1)
ITEM_TODAY: dict[str, date] = {
    "P01": date(2026, 11, 20),
    "P03": date(2026, 11, 20),
    "P05": date(2026, 12, 15),
}
_asked_on: list[date] = [TODAY]


@contextmanager
def asked_on(day: date) -> Iterator[None]:
    """Resolve relative presets from day while the block runs."""
    _asked_on.append(day)
    try:
        yield
    finally:
        _asked_on.pop()


# --------------------------------------------------------------------------------------------
# The 30 questions. params are passed verbatim to the tools by the tests: do not reformat them.
# --------------------------------------------------------------------------------------------
SALES_SUM = {"column": "sales_amount", "agg": "sum"}
QTY_SUM = {"column": "quantity", "agg": "sum"}
TX_COUNT = {"column": "transaction_id", "agg": "count"}

QUESTIONS: list[tuple[str, str, str, Json]] = [
    (
        "S01",
        "What were total sales last month?",
        "aggregate_metric",
        {"metric": SALES_SUM, "date_range": {"preset": "last_month"}},
    ),
    ("S02", "What are total sales overall?", "aggregate_metric", {"metric": SALES_SUM}),
    (
        "S03",
        "What is the average sale amount for orders of 2 or more units this year?",
        "aggregate_metric",
        {
            "metric": {"column": "sales_amount", "agg": "mean"},
            "filters": [{"column": "quantity", "op": "gte", "value": 2}],
            "date_range": {"preset": "year_to_date"},
        },
    ),
    (
        "S04",
        "How many transactions did Toronto Downtown have in the last 30 days?",
        "aggregate_metric",
        {
            "metric": TX_COUNT,
            "filters": [{"column": "store_location", "op": "eq", "value": " toronto downtown "}],
            "date_range": {"preset": "last_30_days"},
        },
    ),
    (
        "S05",
        "How many units were sold online in Q3 2026?",
        "aggregate_metric",
        {
            "metric": QTY_SUM,
            "filters": [{"column": "sales_channel", "op": "eq", "value": "Online"}],
            "date_range": {"start": "2026-07-01", "end": "2026-09-30"},
        },
    ),
    (
        "S06",
        "What were total sales of kit products?",
        "aggregate_metric",
        {
            "metric": SALES_SUM,
            "filters": [{"column": "product_name", "op": "contains", "value": "KIT"}],
        },
    ),
    (
        "S07",
        "What is the median unit price in Electronics and Toys & Games, excluding cash payments?",
        "aggregate_metric",
        {
            "metric": {"column": "unit_price", "agg": "median"},
            "filters": [
                {"column": "category", "op": "in", "value": ["electronics", "Toys & Games"]},
                {"column": "payment_method", "op": "neq", "value": "cash"},
            ],
        },
    ),
    (
        "S08",
        "Sales by store",
        "group_by_dimension",
        {"metric": SALES_SUM, "dimension": "store_location"},
    ),
    (
        "S09",
        "Sales by category last quarter",
        "group_by_dimension",
        {"metric": SALES_SUM, "dimension": "category", "date_range": {"preset": "last_quarter"}},
    ),
    (
        "S10",
        "Average daily sales by store",
        "group_by_dimension",
        {"metric": SALES_SUM, "dimension": "store_location", "normalise": "per_day"},
    ),
    (
        "S11",
        "Number of transactions by payment method, smallest first",
        "group_by_dimension",
        {"metric": TX_COUNT, "dimension": "payment_method", "sort": "asc"},
    ),
    (
        "S12",
        "Top 5 products by sales",
        "top_bottom_n",
        {"metric": SALES_SUM, "dimension": "product_name", "n": 5, "direction": "top"},
    ),
    (
        "S13",
        "Bottom 3 categories by units sold last month",
        "top_bottom_n",
        {
            "metric": QTY_SUM,
            "dimension": "category",
            "n": 3,
            "direction": "bottom",
            "date_range": {"preset": "last_month"},
        },
    ),
    (
        "S14",
        "Top 10 products by number of transactions this year",
        "top_bottom_n",
        {
            "metric": TX_COUNT,
            "dimension": "product_name",
            "n": 10,
            "direction": "top",
            "date_range": {"preset": "year_to_date"},
        },
    ),
    (
        "S15",
        "Monthly sales over the whole period",
        "time_series_summary",
        {"metric": SALES_SUM, "grain": "month"},
    ),
    (
        "S16",
        "Weekly sales last quarter",
        "time_series_summary",
        {"metric": SALES_SUM, "grain": "week", "date_range": {"preset": "last_quarter"}},
    ),
    ("S17", "Quarterly units sold", "time_series_summary", {"metric": QTY_SUM, "grain": "quarter"}),
    (
        "S18",
        "Daily sales over the last 7 days",
        "time_series_summary",
        {"metric": SALES_SUM, "grain": "day", "date_range": {"preset": "last_7_days"}},
    ),
    (
        "S19",
        "Compare sales last month with the same month last year",
        "compare_periods",
        {
            "metric": SALES_SUM,
            "period_a": {"preset": "last_month"},
            "period_b": {"start": "2025-11-01", "end": "2025-11-30"},
        },
    ),
    (
        "S20",
        "Compare November with October 2026 sales by channel",
        "compare_periods",
        {
            "metric": SALES_SUM,
            "period_a": {"start": "2026-11-01", "end": "2026-11-30"},
            "period_b": {"start": "2026-10-01", "end": "2026-10-31"},
            "dimension": "sales_channel",
        },
    ),
    (
        "S21",
        "Compare units sold in Q3 2026 with Q3 2025",
        "compare_periods",
        {
            "metric": QTY_SUM,
            "period_a": {"start": "2026-07-01", "end": "2026-09-30"},
            "period_b": {"start": "2025-07-01", "end": "2025-09-30"},
        },
    ),
    (
        "S22",
        "Compare average sale in the last 30 days with the 30 days before",
        "compare_periods",
        {
            "metric": {"column": "sales_amount", "agg": "mean"},
            # Asked on Dec 1: the last 30 days (Nov 2-Dec 1) have data up to Nov 30 only, so
            # both periods are cut to the same 29 days (owner decision 2026-12-28).
            "period_a": {"start": "2026-11-02", "end": "2026-11-30"},
            "period_b": {"start": "2026-10-03", "end": "2026-10-31"},
        },
    ),
    (
        "S23",
        "Is unit price related to quantity?",
        "correlation_check",
        {"x": "unit_price", "y": "quantity", "method": "pearson"},
    ),
    (
        "S24",
        "Do discounts move with sales amount (rank correlation)?",
        "correlation_check",
        {"x": "discount_amount", "y": "sales_amount", "method": "spearman"},
    ),
    (
        "S25",
        "How do sales and cost relate in Electronics?",
        "correlation_check",
        {
            "x": "sales_amount",
            "y": "cost_amount",
            "method": "pearson",
            "filters": [{"column": "category", "op": "eq", "value": "Electronics"}],
        },
    ),
    (
        "S26",
        "Unusual sales days last quarter",
        "outlier_check",
        {"metric": SALES_SUM, "grain": "day", "date_range": {"preset": "last_quarter"}},
    ),
    (
        "S27",
        "Which products have unusual sales?",
        "outlier_check",
        {"metric": SALES_SUM, "dimension": "product_name"},
    ),
    ("S28", "Describe the dataset", "dataset_overview", {}),
    ("S29", "Which columns have missing values?", "missingness_report", {}),
    (
        "S30",
        "Are there repeated product and date combinations?",
        "duplicate_report",
        {"subset": ["product_id", "transaction_date"]},
    ),
    (
        # One store answers the question: n 1, shown as a table (owner, 2026-12-28).
        "S31",
        "Which store has the highest sales?",
        "top_bottom_n",
        {"metric": SALES_SUM, "dimension": "store_location", "n": 1, "direction": "top"},
    ),
    # Relative periods on the real calendar (owner decision 2026-12-28), asked on ITEM_TODAY.
    (
        # Asked on 2026-11-20: this month so far against the same days of last month.
        "P01",
        "Compare sales this month with last month",
        "compare_periods",
        {
            "metric": SALES_SUM,
            "period_a": {"preset": "month_to_date"},
            "period_b": {"start": "2026-10-01", "end": "2026-10-20"},
        },
    ),
    (
        # Asked on 2026-11-20: this quarter so far against the same days of last quarter.
        "P03",
        "Compare sales this quarter with last quarter",
        "compare_periods",
        {
            "metric": SALES_SUM,
            "period_a": {"start": "2026-10-01", "end": "2026-11-20"},
            "period_b": {"start": "2026-07-01", "end": "2026-08-20"},
        },
    ),
    (
        # Asked on 2026-12-15: the data ends Nov 30, inside this quarter, so both quarters are
        # cut to the days with data (Oct 1-Nov 30 and Jul 1-Aug 31).
        "P05",
        "Compare sales this quarter with last quarter",
        "compare_periods",
        {
            "metric": SALES_SUM,
            "period_a": {"start": "2026-10-01", "end": "2026-11-30"},
            "period_b": {"start": "2026-07-01", "end": "2026-08-31"},
        },
    ),
    (
        # The button of P02's reply, clicked: November against October 2026.
        "F06",
        "Compare November 2026 with October 2026",
        "compare_periods",
        {
            "metric": SALES_SUM,
            "period_a": {"start": "2026-11-01", "end": "2026-11-30"},
            "period_b": {"start": "2026-10-01", "end": "2026-10-31"},
        },
    ),
]

# The enrichment questions, on the demo enriched for Canada, Ontario (owner decisions
# 2026-12-22): weekdays, weekends and holidays are compared per day with recorded sales.
ENRICHED_DATASET = "demo_enriched"
ENRICHED_QUESTIONS: list[tuple[str, str, str, Json]] = [
    (
        "E02",
        "Do public holidays boost sales?",
        "group_by_dimension",
        {"metric": SALES_SUM, "dimension": "is_public_holiday", "normalise": "per_day"},
    ),
    (
        "E03",
        "Which day of the week sells best?",
        "group_by_dimension",
        {"metric": SALES_SUM, "dimension": "day_of_week", "normalise": "per_day"},
    ),
    (
        "E04",
        "Do weekends sell more per day than weekdays?",
        "group_by_dimension",
        {"metric": SALES_SUM, "dimension": "is_weekend", "normalise": "per_day"},
    ),
    (
        "E05",
        "What is our gross profit by category?",
        "group_by_dimension",
        {"dimension": "category", "metric": {"agg": "sum", "column": "gross_profit"}},
    ),
    (
        "E08",
        "What is our gross margin by category?",
        "group_by_dimension",
        {"dimension": "category", "metric": {"agg": "ratio", "column": "gross_margin_pct"}},
    ),
]
# Ratio columns: (numerator, denominator). agg "ratio" = sum(numerator) / sum(denominator) * 100.
RATIO_INPUTS = {"gross_margin_pct": ("gross_profit", "net_sales")}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


# --------------------------------------------------------------------------------------------
# Loading and date ranges
# --------------------------------------------------------------------------------------------
def load_frame() -> pd.DataFrame:
    with (ROOT / DATASET).open(encoding="utf-8", newline="") as handle:
        df = pd.read_csv(handle, dtype={c: str for c in TEXT_COLUMNS})
    df[DATE_COLUMN] = pd.to_datetime(df[DATE_COLUMN], format="%Y-%m-%d")
    return df


def enriched_frame(df: pd.DataFrame) -> pd.DataFrame:
    """The derived columns the enrichment items group by, for Canada, Ontario (public
    holidays of the holidays package)."""
    days = df[DATE_COLUMN].dt.normalize()
    ontario = holidays.country_holidays(
        "CA", subdiv="ON", years=sorted(days.dt.year.unique()), categories=("public",)
    )
    net_sales = df["sales_amount"] - df["discount_amount"]
    gross_profit = net_sales - df["cost_amount"]
    gross_margin_pct = (gross_profit / net_sales.where(net_sales != 0)) * 100
    return df.assign(
        day_of_week=days.dt.day_name(),
        is_weekend=days.dt.day_of_week >= 5,
        is_public_holiday=days.dt.date.map(lambda d: d in ontario),
        net_sales=net_sales,
        gross_profit=gross_profit,
        gross_margin_pct=gross_margin_pct,
    )


def _quarter_start(day: pd.Timestamp) -> pd.Timestamp:
    return pd.Timestamp(day.year, 3 * ((day.month - 1) // 3) + 1, 1)


def _preset_range(preset: str, today: pd.Timestamp, n: int | None) -> tuple[Any, Any]:
    """A preset's calendar dates counted from the day the question is asked (the real
    calendar, owner decision 2026-12-28): last_month and last_quarter are the previous full
    month and quarter."""
    month_start = today.replace(day=1)
    previous_month_end = month_start - pd.Timedelta(days=1)
    previous_quarter_end = _quarter_start(today) - pd.Timedelta(days=1)
    ranges: dict[str, tuple[Any, Any]] = {
        "full": (None, None),
        "last_7_days": (today - pd.Timedelta(days=6), today),
        "last_30_days": (today - pd.Timedelta(days=29), today),
        "last_n_days": (today - pd.Timedelta(days=(n or 1) - 1), today),
        "last_month": (previous_month_end.replace(day=1), previous_month_end),
        "month_to_date": (month_start, today),
        "last_quarter": (_quarter_start(previous_quarter_end), previous_quarter_end),
        "year_to_date": (pd.Timestamp(today.year, 1, 1), today),
    }
    return ranges[preset]


def resolve_range(spec: Json | None, df: pd.DataFrame) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Resolve a date_range spec to inclusive [start, end], clipped to the data range."""
    data_start, data_end = df[DATE_COLUMN].min(), df[DATE_COLUMN].max()
    spec = spec or {"preset": "full"}
    if "preset" in spec:
        start, end = _preset_range(spec["preset"], pd.Timestamp(_asked_on[-1]), spec.get("n"))
    else:
        start, end = pd.Timestamp(spec["start"]), pd.Timestamp(spec["end"])
    start = data_start if start is None else max(start, data_start)
    end = data_end if end is None else min(end, data_end)
    return start, end


def in_range(df: pd.DataFrame, bounds: tuple[pd.Timestamp, pd.Timestamp]) -> pd.DataFrame:
    return df[(df[DATE_COLUMN] >= bounds[0]) & (df[DATE_COLUMN] <= bounds[1])]


# --------------------------------------------------------------------------------------------
# Filters and aggregation
# --------------------------------------------------------------------------------------------
def _norm(value: Any) -> str:
    return str(value).strip().casefold()


def _text_mask(series: pd.Series, op: str, value: Any) -> pd.Series:
    if op == "contains":
        needle = str(value).casefold()
        return series.map(lambda cell: isinstance(cell, str) and needle in cell.casefold())
    cells = series.map(lambda cell: _norm(cell) if isinstance(cell, str) else None)
    if op in ("in", "not_in"):
        wanted = {_norm(v) for v in value}
        hit = cells.map(lambda cell: cell in wanted)
        return hit if op == "in" else ~hit & cells.notna()
    hit = cells == _norm(value)
    return hit if op == "eq" else ~hit & cells.notna()


def _numeric_mask(series: pd.Series, op: str, value: Any) -> pd.Series:
    ops: dict[str, Callable[[], pd.Series]] = {
        "eq": lambda: series == value,
        "neq": lambda: series.notna() & (series != value),
        "gt": lambda: series > value,
        "gte": lambda: series >= value,
        "lt": lambda: series < value,
        "lte": lambda: series <= value,
        "between": lambda: (series >= value[0]) & (series <= value[1]),
        "in": lambda: series.isin(value),
        "not_in": lambda: series.notna() & ~series.isin(value),
    }
    return ops[op]()


def apply_filters(df: pd.DataFrame, filters: list[Json] | None) -> pd.DataFrame:
    mask = pd.Series(True, index=df.index)
    for flt in filters or []:
        column, op, value = flt["column"], flt["op"], flt["value"]
        if column in TEXT_COLUMNS:
            mask &= _text_mask(df[column], op, value).astype(bool)
        else:
            mask &= _numeric_mask(df[column], op, value).astype(bool)
    return df[mask]


def aggregate(series: pd.Series, agg: str) -> Any:
    """Sum over no rows is 0; over rows that all lack a value it is empty (None), like the
    other aggregations (fix/rows-used-blank-measures)."""
    present = series.dropna()
    if agg == "sum":
        if len(present) == 0:
            return 0 if len(series) == 0 else None
        return present.sum()
    if agg == "count":
        return int(present.count())
    if agg == "count_distinct":
        return int(present.nunique())
    if len(present) == 0:
        return None
    return getattr(present, agg)()


def ratio_value(frame: pd.DataFrame, column: str) -> float | None:
    """sum(numerator) / sum(denominator) * 100 over rows with both inputs present; None when
    there are no such rows or the denominator sums to zero."""
    numerator, denominator = RATIO_INPUTS[column]
    pair = frame[[numerator, denominator]].dropna()
    total = pair[denominator].sum()
    if len(pair) == 0 or total == 0:
        return None
    return float(pair[numerator].sum() / total * 100)


def rows_behind(frame: pd.DataFrame, metric: Json) -> int:
    """The rows a value uses: all rows for counts; for ratio the rows with both inputs; else
    the rows with a value of the column."""
    if metric["agg"] in ("count", "count_distinct"):
        return len(frame)
    if metric["agg"] == "ratio":
        return len(frame[list(RATIO_INPUTS[metric["column"]])].dropna())
    return int(frame[metric["column"]].notna().sum())


def metric_value(frame: pd.DataFrame, metric: Json) -> Any:
    if metric["agg"] == "ratio":
        return ratio_value(frame, metric["column"])
    return aggregate(frame[metric["column"]], metric["agg"])


def scoped(
    df: pd.DataFrame, params: Json
) -> tuple[pd.DataFrame, tuple[pd.Timestamp, pd.Timestamp]]:
    bounds = resolve_range(params.get("date_range"), df)
    return apply_filters(in_range(df, bounds), params.get("filters")), bounds


def group_values(frame: pd.DataFrame, metric: Json, dimension: str) -> list[Json]:
    rows = []
    for key, group in frame.groupby(dimension, sort=True):
        value = metric_value(group, metric)
        label = bool(key) if isinstance(key, bool | np.bool_) else str(key)
        rows.append(
            {"key": label, "value": value, "rows": rows_behind(group, metric), "_frame": group}
        )
    return rows


def sort_rows(rows: list[Json], descending: bool) -> list[Json]:
    """Sort by value (desc or asc), ties by key text ascending; null values last."""
    by_key = sorted(rows, key=lambda r: str(r["key"]))
    present = [r for r in by_key if r["value"] is not None]
    missing = [r for r in by_key if r["value"] is None]
    return sorted(present, key=lambda r: r["value"], reverse=descending) + missing


# --------------------------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------------------------
def tool_aggregate_metric(df: pd.DataFrame, params: Json) -> Json:
    frame, _ = scoped(df, params)
    metric = params["metric"]
    return {
        "value": aggregate(frame[metric["column"]], metric["agg"]),
        "row_count_used": rows_behind(frame, metric),
    }


def tool_group_by_dimension(df: pd.DataFrame, params: Json) -> Json:
    frame, _ = scoped(df, params)
    rows = group_values(frame, params["metric"], params["dimension"])
    if params.get("normalise") == "per_day":
        for row in rows:
            row["days"] = int(row["_frame"][DATE_COLUMN].nunique())
            row["value"] = row["value"] / row["days"]
    descending = params.get("sort", "desc") == "desc"
    ordered = sort_rows(rows, descending=descending)
    if params["dimension"] == "day_of_week":  # calendar order, ranked by value
        for rank, row in enumerate(ordered, start=1):
            row["rank"] = rank
        ordered = sorted(ordered, key=lambda r: WEEKDAYS.index(r["key"]))
    return {"rows": [{k: v for k, v in r.items() if k != "_frame"} for r in ordered]}


def tool_top_bottom_n(df: pd.DataFrame, params: Json) -> Json:
    frame, _ = scoped(df, params)
    rows = group_values(frame, params["metric"], params["dimension"])
    ordered = sort_rows(rows, descending=params["direction"] == "top")[: params["n"]]
    return {
        "rows": [
            {"rank": i, "key": r["key"], "value": r["value"]} for i, r in enumerate(ordered, 1)
        ]
    }


def floor_period(day: pd.Timestamp, grain: str) -> pd.Timestamp:
    if grain == "week":
        return day - pd.Timedelta(days=day.weekday())
    if grain == "month":
        return day.replace(day=1)
    if grain == "quarter":
        return _quarter_start(day)
    return day


def period_values(frame: pd.DataFrame, metric: Json, grain: str) -> dict[pd.Timestamp, Json]:
    periods = frame[DATE_COLUMN].map(lambda d: floor_period(d, grain))
    out = {}
    for start, group in frame.groupby(periods, sort=True):
        out[start] = {
            "value": aggregate(group[metric["column"]], metric["agg"]),
            "rows": rows_behind(group, metric),
        }
    return out


def tool_time_series_summary(df: pd.DataFrame, params: Json) -> Json:
    frame, bounds = scoped(df, params)
    metric, grain = params["metric"], params["grain"]
    found = period_values(frame, metric, grain)
    empty_value = 0 if metric["agg"] in ADDITIVE_AGGS else None
    first, last = floor_period(bounds[0], grain), floor_period(bounds[1], grain)
    rows = []
    for start in pd.date_range(first, last, freq=GRAIN_FREQ[grain]):
        hit = found.get(start, {"value": empty_value, "rows": 0})
        rows.append({"period_start": iso(start), "value": hit["value"], "rows": hit["rows"]})
    values = [r["value"] for r in rows if r["value"] is not None]
    summary = {
        "mean": float(np.mean(values)) if values else None,
        "min": min(values) if values else None,
        "max": max(values) if values else None,
    }
    return {"rows": rows, "summary": summary}


def change_of(value_a: Any, value_b: Any) -> Json:
    if value_a is None or value_b is None:
        return {"change": None, "pct_change": None}
    change = value_a - value_b
    pct = None if value_b == 0 else change / abs(value_b) * 100
    return {"change": change, "pct_change": pct}


def _dimension_comparison(frame_a: pd.DataFrame, frame_b: pd.DataFrame, params: Json) -> list[Json]:
    metric, dimension = params["metric"], params["dimension"]
    empty_value = 0 if metric["agg"] in ADDITIVE_AGGS else None
    a = {r["key"]: r["value"] for r in group_values(frame_a, metric, dimension)}
    b = {r["key"]: r["value"] for r in group_values(frame_b, metric, dimension)}
    rows = []
    for key in sorted(set(a) | set(b)):
        value_a, value_b = a.get(key, empty_value), b.get(key, empty_value)
        rows.append(
            {"key": key, "value_a": value_a, "value_b": value_b, **change_of(value_a, value_b)}
        )
    with_change = [r for r in rows if r["change"] is not None]
    without = [r for r in rows if r["change"] is None]
    return sorted(with_change, key=lambda r: r["change"], reverse=True) + without


def tool_compare_periods(df: pd.DataFrame, params: Json) -> Json:
    metric = params["metric"]
    frame_a = apply_filters(
        in_range(df, resolve_range(params["period_a"], df)), params.get("filters")
    )
    frame_b = apply_filters(
        in_range(df, resolve_range(params["period_b"], df)), params.get("filters")
    )
    value_a = aggregate(frame_a[metric["column"]], metric["agg"])
    value_b = aggregate(frame_b[metric["column"]], metric["agg"])
    result: Json = {"value_a": value_a, "value_b": value_b, **change_of(value_a, value_b)}
    if params.get("dimension"):
        result["rows"] = _dimension_comparison(frame_a, frame_b, params)
    return result


def pearson(x: np.ndarray, y: np.ndarray) -> float | None:
    if len(x) < 2 or np.std(x) == 0 or np.std(y) == 0:
        return None
    return float(np.corrcoef(x, y)[0, 1])


def tool_correlation_check(df: pd.DataFrame, params: Json) -> Json:
    frame, _ = scoped(df, params)
    pair = frame[[params["x"], params["y"]]].dropna()
    x, y = pair[params["x"]], pair[params["y"]]
    if params.get("method", "pearson") == "spearman":
        x, y = x.rank(method="average"), y.rank(method="average")
    return {"coefficient": pearson(x.to_numpy(float), y.to_numpy(float)), "n": len(pair)}


def tool_outlier_check(df: pd.DataFrame, params: Json) -> Json:
    frame, _ = scoped(df, params)
    metric = params["metric"]
    if params.get("dimension"):
        groups = group_values(frame, metric, params["dimension"])
        points = [(r["key"], r["value"]) for r in groups]
    else:
        found = period_values(frame, metric, params["grain"])
        points = [(iso(start), hit["value"]) for start, hit in found.items()]
    points = sorted((k, v) for k, v in points if v is not None)
    values = np.array([v for _, v in points], dtype=float)
    q1, q3 = float(np.percentile(values, 25)), float(np.percentile(values, 75))
    iqr = q3 - q1
    lower, upper = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    flagged = [
        {"key": k, "value": v, "direction": "low" if v < lower else "high"}
        for k, v in points
        if v < lower or v > upper
    ]
    bounds = {"q1": q1, "q3": q3, "iqr": iqr, "lower": lower, "upper": upper}
    return {"bounds": bounds, "flagged": flagged}


def tool_dataset_overview(df: pd.DataFrame, params: Json) -> Json:
    return {
        "row_count": len(df),
        "column_count": len(df.columns),
        "date_start": iso(df[DATE_COLUMN].min()),
        "date_end": iso(df[DATE_COLUMN].max()),
        "missing_cells": int(df.isna().sum().sum()),
        "duplicate_rows": int(df.duplicated(keep="first").sum()),
    }


def tool_missingness_report(df: pd.DataFrame, params: Json) -> Json:
    return {"columns": [{"column": c, "missing": int(df[c].isna().sum())} for c in df.columns]}


def tool_duplicate_report(df: pd.DataFrame, params: Json) -> Json:
    subset = params.get("subset") or None
    return {"duplicate_rows": int(df.duplicated(subset=subset, keep="first").sum())}


TOOLS: dict[str, Callable[[pd.DataFrame, Json], Json]] = {
    "aggregate_metric": tool_aggregate_metric,
    "group_by_dimension": tool_group_by_dimension,
    "top_bottom_n": tool_top_bottom_n,
    "time_series_summary": tool_time_series_summary,
    "compare_periods": tool_compare_periods,
    "correlation_check": tool_correlation_check,
    "outlier_check": tool_outlier_check,
    "dataset_overview": tool_dataset_overview,
    "missingness_report": tool_missingness_report,
    "duplicate_report": tool_duplicate_report,
}


# --------------------------------------------------------------------------------------------
# Interpretation record, JSON cleaning and output
# --------------------------------------------------------------------------------------------
def iso(day: pd.Timestamp | date) -> str:
    return pd.Timestamp(day).strftime("%Y-%m-%d")


def _range_record(spec: Json | None, df: pd.DataFrame) -> Json:
    start, end = resolve_range(spec, df)
    return {"spec": spec or {"preset": "full"}, "start": iso(start), "end": iso(end)}


def interpretation(df: pd.DataFrame, tool: str, params: Json) -> Json:
    metric = params.get("metric", {})
    record: Json = {
        "today": iso(_asked_on[-1]),
        "column": metric.get("column") or [params[k] for k in ("x", "y") if k in params] or None,
        "aggregation": metric.get("agg") or params.get("method"),
        "filters": params.get("filters", []),
        "grouping": params.get("dimension") or params.get("grain"),
    }
    if tool == "compare_periods":
        record["period_a"] = _range_record(params["period_a"], df)
        record["period_b"] = _range_record(params["period_b"], df)
    elif tool not in ("dataset_overview", "missingness_report", "duplicate_report"):
        record["date_range"] = _range_record(params.get("date_range"), df)
    if metric.get("agg") == "ratio":
        numerator, denominator = RATIO_INPUTS[metric["column"]]
        record["formula"] = f"sum({numerator}) / sum({denominator}) * 100 per group"
    return record


def clean(value: Any) -> Any:
    """Make a value JSON-safe: floats rounded to 6 decimals, NaN/inf to null, ints stay ints."""
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [clean(v) for v in value]
    if isinstance(value, bool | np.bool_):
        return bool(value)
    if isinstance(value, int | np.integer):
        return int(value)
    if isinstance(value, float | np.floating):
        number = float(value)
        return round(number, 6) + 0.0 if math.isfinite(number) else None
    return value


def build_key() -> Json:
    df = load_frame()
    items = []
    for item_id, question, tool, params in QUESTIONS:
        day = ITEM_TODAY.get(item_id, TODAY)
        with asked_on(day):
            items.append(
                {
                    "id": item_id,
                    "question": question,
                    "tool": tool,
                    "params": params,
                    **({"today": iso(day)} if item_id in ITEM_TODAY else {}),
                    "expected": TOOLS[tool](df, params),
                    "interpretation": interpretation(df, tool, params),
                    "status": "ok",
                }
            )
    enriched = enriched_frame(df)
    for item_id, question, tool, params in ENRICHED_QUESTIONS:
        items.append(
            {
                "id": item_id,
                "question": question,
                "tool": tool,
                "params": params,
                "dataset": ENRICHED_DATASET,
                "expected": TOOLS[tool](enriched, params),
                "interpretation": interpretation(enriched, tool, params),
                "status": "ok",
            }
        )
    return clean(
        {
            "dataset": DATASET,
            "data_end": iso(df[DATE_COLUMN].max()),
            "today": iso(TODAY),
            "items": items,
        }
    )


def render(key: Json) -> str:
    return json.dumps(key, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the committed key differs")
    args = parser.parse_args()
    text = render(build_key())
    if args.check:
        if not KEY_PATH.exists():
            print(f"{KEY_PATH.relative_to(ROOT)} is missing; run the script without --check")
            return 1
        committed = KEY_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
        if committed != text:
            print("answer key is out of date; run: uv run python scripts/compute_answer_key.py")
            return 1
        print("answer key is up to date")
        return 0
    with KEY_PATH.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print(f"wrote {KEY_PATH.relative_to(ROOT)} ({len(QUESTIONS) + len(ENRICHED_QUESTIONS)} items)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
