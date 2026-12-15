"""app/analytics/params.py: parameter models, dataset-aware validation and date anchoring.

Datasets go through the real upload path (CSV reader, profiling, Parquet round trip) so the
types and roles match what the tools will see.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import TypeAdapter, ValidationError

from app.analytics.params import (
    FALLBACK_TIME_ZONE,
    MAX_FILTERS,
    DatasetContext,
    DateRange,
    Filter,
    Filters,
    Metric,
    ParameterError,
    apply_filters,
    date_mask,
    filter_mask,
    resolve_date_range,
    validate_filters,
    validate_metric,
)
from app.frames.loader import read_parquet_frame
from app.ingestion.csv_reader import read_csv
from app.ingestion.pipeline import to_parquet
from app.profiling import profile_table
from app.schemas.datasets import CONFIRM_BELOW, ColumnRole, DatasetColumn
from tests.conftest import make_settings

SETTINGS = make_settings()


def context(csv_text: str, roles: dict[str, ColumnRole] | None = None) -> DatasetContext:
    """A dataset as the tools see it: profiled, stored as Parquet, read back."""
    profiled = profile_table(read_csv(csv_text.encode("utf-8"), SETTINGS))
    frame = read_parquet_frame(to_parquet(profiled))
    confirmed = roles or {}
    columns = [
        DatasetColumn(
            position=c.position,
            column_name=c.name,
            source_name=c.source_name,
            inferred_type=c.inferred_type,
            suggested_role=c.suggested_role,
            role_confidence=c.role_confidence,
            needs_confirmation=c.name not in confirmed and c.role_confidence < CONFIRM_BELOW,
            confirmed_role=confirmed.get(c.name),
            description=None,
            unit=None,
        )
        for c in profiled.profile.columns
    ]
    return DatasetContext(columns=columns, frame=frame)


def manual_context(frame: pd.DataFrame, types: dict[str, str]) -> DatasetContext:
    columns = [
        DatasetColumn(
            position=i,
            column_name=name,
            source_name=name,
            inferred_type=types[name],
            suggested_role="date" if types[name] in ("date", "datetime") else "other",
            role_confidence=0.95,
            needs_confirmation=False,
            confirmed_role=None,
            description=None,
            unit=None,
        )
        for i, name in enumerate(frame.columns)
    ]
    return DatasetContext(columns=columns, frame=frame)


def dated(days: list[date]) -> DatasetContext:
    frame = pd.DataFrame({"day": days, "units": range(len(days))})
    return manual_context(frame, {"day": "date", "units": "integer"})


def span(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


SALES = (
    "order_date,product,sales_amount,payment_method,amount\n"
    "2024-02-27,Mug,10.5,card,3\n"
    "2024-02-28,Tea,20,cash,4\n"
    "2024-02-29,Mug,,card,5\n"
    "2024-03-01,Pot,7.25,,6\n"
)


def assert_names_column(error: ParameterError, name: str) -> None:
    assert error.status_code == 422
    assert error.code == "invalid_parameters"
    assert f"'{name}'" in error.message


# ----- metrics -----


def test_metric_on_a_revenue_column_is_accepted() -> None:
    ctx = context(SALES)
    metric = Metric(column="sales_amount", agg="sum")
    assert validate_metric(metric, ctx, roles=frozenset({"revenue"})) == metric


@pytest.mark.parametrize(
    ("metric", "column", "fragment"),
    [
        (Metric(column="nope", agg="sum"), "nope", "not in this dataset"),
        (Metric(column="product", agg="sum"), "product", "cannot be used with sum"),
        (Metric(column="order_date", agg="mean"), "order_date", "cannot be used with mean"),
    ],
)
def test_metric_column_must_exist_and_fit_the_aggregation(
    metric: Metric, column: str, fragment: str
) -> None:
    with pytest.raises(ParameterError) as caught:
        validate_metric(metric, context(SALES))
    assert_names_column(caught.value, column)
    assert fragment in caught.value.message


def test_counts_and_min_max_accept_their_types() -> None:
    ctx = context(SALES)
    validate_metric(Metric(column="product", agg="count_distinct"), ctx)
    validate_metric(Metric(column="product", agg="count"), ctx)
    validate_metric(Metric(column="order_date", agg="max"), ctx)


def test_metric_needs_the_right_role() -> None:
    ctx = context(SALES)
    with pytest.raises(ParameterError) as caught:
        validate_metric(Metric(column="sales_amount", agg="sum"), ctx, roles=frozenset({"cost"}))
    assert_names_column(caught.value, "sales_amount")
    assert "needs the role cost, not revenue" in caught.value.message


def test_a_role_that_needs_confirmation_must_be_confirmed() -> None:
    # "amount" is suggested as revenue with confidence 0.6: below CONFIRM_BELOW.
    with pytest.raises(ParameterError) as caught:
        validate_metric(
            Metric(column="amount", agg="sum"), context(SALES), roles=frozenset({"revenue"})
        )
    assert "confirm the role" in caught.value.message
    confirmed = context(SALES, roles={"amount": "quantity"})
    metric = Metric(column="amount", agg="sum")
    assert validate_metric(metric, confirmed, roles=frozenset({"quantity"})) == metric


def test_an_unconfirmed_column_without_the_role_reports_none() -> None:
    with pytest.raises(ParameterError) as caught:
        validate_metric(
            Metric(column="amount", agg="sum"), context(SALES), roles=frozenset({"cost"})
        )
    assert "not none" in caught.value.message


def test_column_names_in_messages_are_cleaned_and_capped() -> None:
    with pytest.raises(ParameterError) as caught:
        validate_metric(Metric(column="x\x07  ‮" + "y" * 150, agg="count"), context(SALES))
    for hidden in ("\x07", " ", " ", "‮"):
        assert hidden not in caught.value.message
    assert "y" * 101 not in caught.value.message


# ----- filter models -----


@pytest.mark.parametrize(
    "raw",
    [
        {"column": "a", "op": "in", "value": "x"},
        {"column": "a", "op": "in", "value": []},
        {"column": "a", "op": "between", "value": [1]},
        {"column": "a", "op": "eq", "value": [1, 2]},
        {"column": "a", "op": "regex", "value": "x"},
        {"column": "a", "op": "eq", "value": 1, "expr": "1=1"},
        {"column": "a", "op": "in", "value": list(range(101))},
    ],
)
def test_filter_model_refuses_malformed_filters(raw: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Filter.model_validate(raw)


def test_at_most_five_filters() -> None:
    six = [{"column": "product", "op": "eq", "value": "Mug"}] * (MAX_FILTERS + 1)
    with pytest.raises(ValidationError):
        TypeAdapter(Filters).validate_python(six)
    with pytest.raises(ParameterError, match="at most 5"):
        validate_filters([Filter.model_validate(f) for f in six], context(SALES))


# ----- filter values and application -----


def run(ctx: DatasetContext, *filters: dict[str, Any]) -> pd.DataFrame:
    resolved = validate_filters([Filter.model_validate(f) for f in filters], ctx)
    return apply_filters(ctx.frame, resolved)


def test_values_are_coerced_to_the_column_type() -> None:
    ctx = context(SALES)
    rows = run(
        ctx,
        {"column": "sales_amount", "op": "gte", "value": "10"},
        {"column": "order_date", "op": "between", "value": ["2024-02-01", "2024-02-28"]},
        {"column": "product", "op": "in", "value": ["Mug", "Tea"]},
    )
    assert list(rows["sales_amount"]) == [10.5, 20.0]


def test_contains_is_a_case_insensitive_literal() -> None:
    ctx = context("note\nA.B\naxb\nnone\n")
    assert list(run(ctx, {"column": "note", "op": "contains", "value": "a.b"})["note"]) == ["A.B"]


def test_missing_values_never_match_even_negative_operators() -> None:
    ctx = context(SALES)
    assert len(run(ctx, {"column": "sales_amount", "op": "neq", "value": 1})) == 3
    assert len(run(ctx, {"column": "payment_method", "op": "not_in", "value": ["card"]})) == 1


CITIES = manual_context(
    pd.DataFrame({"city": ["Toronto", " Toronto ", "TORONTO", "Ottawa", None, "Toronto Island"]}),
    {"city": "category"},
)


@pytest.mark.parametrize(
    ("op", "value", "expected"),
    [
        ("eq", "toronto", ["Toronto", " Toronto ", "TORONTO"]),
        ("eq", "  TorontO ", ["Toronto", " Toronto ", "TORONTO"]),
        ("neq", "toronto", ["Ottawa", "Toronto Island"]),
        ("in", ["ottawa", "toronto island "], ["Ottawa", "Toronto Island"]),
        ("not_in", ["TORONTO"], ["Ottawa", "Toronto Island"]),
        ("contains", "ISLAND", ["Toronto Island"]),
    ],
)
def test_text_filters_ignore_case_and_surrounding_spaces(
    op: str, value: Any, expected: list[str]
) -> None:
    # The missing city never matches, not even neq or not_in.
    assert list(run(CITIES, {"column": "city", "op": op, "value": value})["city"]) == expected


def test_boolean_and_datetime_filters() -> None:
    ctx = context("ts,ok\n2026-03-08 01:30:00,true\n2026-03-08 03:30:00,False\n")
    assert len(run(ctx, {"column": "ok", "op": "eq", "value": "TRUE"})) == 1
    later = run(ctx, {"column": "ts", "op": "gt", "value": "2026-03-08T02:00:00"})
    assert len(later) == 1
    # An offset is converted to the business time zone (America/Toronto by default) first:
    # 07:00 UTC on 8 Mar 2026 is 03:00 EDT, just after the spring-forward gap.
    offset = run(ctx, {"column": "ts", "op": "lt", "value": "2026-03-08T07:00:00+00:00"})
    assert list(offset["ok"]) == [True]


@pytest.mark.parametrize(
    ("filter_", "column", "fragment"),
    [
        ({"column": "sales_amount", "op": "gt", "value": "abc"}, "sales_amount", "needs numbers"),
        ({"column": "sales_amount", "op": "gt", "value": True}, "sales_amount", "not true/false"),
        ({"column": "sales_amount", "op": "gt", "value": math.nan}, "sales_amount", "finite"),
        ({"column": "sales_amount", "op": "lt", "value": math.inf}, "sales_amount", "finite"),
        ({"column": "sales_amount", "op": "eq", "value": "-Infinity"}, "sales_amount", "finite"),
        ({"column": "sales_amount", "op": "gt", "value": 10**400}, "sales_amount", "numbers"),
        ({"column": "order_date", "op": "gt", "value": "31/12/2024"}, "order_date", "YYYY-MM-DD"),
        ({"column": "order_date", "op": "gt", "value": 20240101}, "order_date", "YYYY-MM-DD"),
        ({"column": "product", "op": "gt", "value": "M"}, "product", "cannot use gt"),
        ({"column": "sales_amount", "op": "contains", "value": "1"}, "sales_amount", "text"),
        ({"column": "product", "op": "contains", "value": ""}, "product", "text to look for"),
        ({"column": "product", "op": "eq", "value": math.nan}, "product", "text values"),
        ({"column": "nope", "op": "eq", "value": 1}, "nope", "not in this dataset"),
        (
            {"column": "sales_amount", "op": "between", "value": [5, 1]},
            "sales_amount",
            "low <= high",
        ),
    ],
)
def test_bad_filter_values_name_the_column(
    filter_: dict[str, Any], column: str, fragment: str
) -> None:
    with pytest.raises(ParameterError) as caught:
        validate_filters([Filter.model_validate(filter_)], context(SALES))
    assert_names_column(caught.value, column)
    assert fragment in caught.value.message


def test_bad_boolean_and_datetime_values() -> None:
    ctx = context("ts,ok\n2026-03-08 01:30:00,true\n2026-03-08 03:30:00,false\n")
    for filter_, fragment in (
        ({"column": "ok", "op": "eq", "value": "yes"}, "true or false"),
        ({"column": "ts", "op": "gt", "value": "tomorrow"}, "date-times"),
        ({"column": "ts", "op": "gt", "value": 5}, "date-times"),
    ):
        with pytest.raises(ParameterError, match=fragment):
            validate_filters([Filter.model_validate(filter_)], ctx)


def test_text_columns_compare_numbers_and_booleans_as_text() -> None:
    ctx = context("code\n7\nx\ntrue\n")
    assert len(run(ctx, {"column": "code", "op": "in", "value": [7, True]})) == 2


def test_filter_on_thousands_text_uses_the_numbers() -> None:
    # TD-024: "1,234"-style text in a comma CSV is read as thousands, so filters see 2500.
    ctx = context('id,revenue\n1,"1,234"\n2,"2,500"\n3,"12,500"\n')
    rows = run(ctx, {"column": "revenue", "op": "gt", "value": 2000})
    assert list(rows["revenue"]) == [2500, 12500]
    assert list(run(ctx, {"column": "revenue", "op": "eq", "value": "1234"})["id"]) == [1]


def test_nan_and_infinite_data_never_match() -> None:
    frame = pd.DataFrame({"v": [1.0, math.inf, math.nan, -math.inf, 5.0]})
    ctx = manual_context(frame, {"v": "decimal"})
    for op, value in (("gt", -1e300), ("lt", 1e300), ("neq", 0)):
        rows = run(ctx, {"column": "v", "op": op, "value": value})
        assert list(rows["v"]) == [1.0, 5.0]


def test_filters_can_return_no_rows() -> None:
    ctx = context(SALES)
    rows = run(ctx, {"column": "product", "op": "eq", "value": "Kettle"})
    assert rows.empty
    assert list(rows.columns) == list(ctx.frame.columns)


# ----- date anchoring -----


def resolve(ctx: DatasetContext, **kwargs: Any) -> Any:
    raw = kwargs.pop("range", None)
    return resolve_date_range(DateRange(**raw) if raw else None, ctx, **kwargs)


@pytest.mark.parametrize(
    ("preset", "n", "start", "end", "partial", "empty"),
    [
        ("full", None, date(2024, 1, 15), date(2024, 3, 31), False, False),
        ("last_7_days", None, date(2024, 3, 25), date(2024, 3, 31), False, False),
        ("last_30_days", None, date(2024, 3, 2), date(2024, 3, 31), False, False),
        ("last_n_days", 3, date(2024, 3, 29), date(2024, 3, 31), False, False),
        # The anchor (2024-03-31) ends a month and a quarter: both mean the anchor's own.
        ("last_month", None, date(2024, 3, 1), date(2024, 3, 31), False, False),
        ("month_to_date", None, date(2024, 3, 1), date(2024, 3, 31), False, False),
        ("year_to_date", None, date(2024, 1, 15), date(2024, 3, 31), True, False),
        ("last_n_days", 400, date(2024, 1, 15), date(2024, 3, 31), True, False),
        ("last_quarter", None, date(2024, 1, 15), date(2024, 3, 31), True, False),
    ],
)
def test_presets_resolve_against_the_latest_date(
    preset: str, n: int | None, start: date, end: date, partial: bool, empty: bool
) -> None:
    ctx = dated(span(date(2024, 1, 15), date(2024, 3, 31)))
    resolved = resolve(ctx, range={"preset": preset, "n": n})
    assert (resolved.start, resolved.end) == (start, end)
    assert (resolved.partial, resolved.empty) == (partial, empty)
    assert resolved.anchor_date == date(2024, 3, 31)
    codes = {w.code for w in resolved.warnings}
    assert ("partial_period" in codes) == partial
    assert ("empty_period" in codes) == empty


def test_last_quarter_after_a_quarter_end_and_month_ends() -> None:
    ctx = dated(span(date(2023, 11, 1), date(2024, 5, 31)))
    quarter = resolve(ctx, range={"preset": "last_quarter"})
    assert (quarter.start, quarter.end, quarter.partial) == (
        date(2024, 1, 1),
        date(2024, 3, 31),
        False,
    )
    month = resolve(ctx, range={"preset": "last_month"})  # May 31 ends May: May itself
    assert (month.start, month.end) == (date(2024, 5, 1), date(2024, 5, 31))
    mid_january = dated(span(date(2023, 12, 1), date(2024, 1, 30)))
    december = resolve(mid_january, range={"preset": "last_month"})
    assert (december.start, december.end) == (date(2023, 12, 1), date(2023, 12, 31))


def test_unfinished_month_is_flagged_partial() -> None:
    ctx = dated(span(date(2023, 2, 1), date(2023, 2, 15)))
    resolved = resolve(ctx, range={"preset": "month_to_date"})
    assert (resolved.start, resolved.end, resolved.partial) == (
        date(2023, 2, 1),
        date(2023, 2, 15),
        True,
    )
    year_end = dated(span(date(2023, 1, 1), date(2023, 12, 31)))
    assert not resolve(year_end, range={"preset": "year_to_date"}).partial


def test_explicit_range_is_clipped_to_the_data() -> None:
    ctx = dated(span(date(2024, 1, 15), date(2024, 3, 31)))
    resolved = resolve(ctx, range={"start": "2024-01-01", "end": "2024-01-31"})
    assert (resolved.period_start, resolved.start, resolved.end) == (
        date(2024, 1, 1),
        date(2024, 1, 15),
        date(2024, 1, 31),
    )
    assert resolved.partial
    outside = resolve(ctx, range={"start": "2025-01-01", "end": "2025-01-31"})
    assert outside.empty
    assert int(date_mask(ctx.frame, outside).sum()) == 0


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"start": "2024-01-01"},
        {"start": "2024-02-01", "end": "2024-01-01"},
        {"start": "2024-01-01", "end": "2024-01-02", "preset": "full"},
        {"preset": "last_n_days"},
        {"preset": "last_7_days", "n": 3},
        {"preset": "last_n_days", "n": 0},
        {"preset": "last_n_days", "n": 3661},
        {"preset": "next_week"},
    ],
)
def test_malformed_date_ranges_are_refused(raw: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DateRange.model_validate(raw)


def test_anchor_today_uses_the_business_time_zone_across_dst() -> None:
    # Toronto springs forward on 8 Mar 2026. 03:30 UTC on 9 Mar is still 8 Mar in Toronto.
    ctx = dated(span(date(2026, 2, 1), date(2026, 3, 10)))
    now = datetime(2026, 3, 9, 3, 30, tzinfo=UTC)
    toronto = resolve(
        ctx, range={"preset": "last_7_days"}, anchor="today", time_zone="America/Toronto", now=now
    )
    assert (toronto.anchor_date, toronto.start, toronto.end) == (
        date(2026, 3, 8),
        date(2026, 3, 2),
        date(2026, 3, 8),
    )
    assert toronto.time_zone == "America/Toronto"
    assert toronto.warnings == []
    utc = resolve(ctx, range={"preset": "last_7_days"}, anchor="today", time_zone="UTC", now=now)
    assert utc.anchor_date == date(2026, 3, 9)


def test_dst_change_does_not_shift_datetime_periods() -> None:
    # Fall back in Toronto on 1 Nov 2026: 01:30 happens twice; calendar dates are unaffected.
    ctx = context(
        "ts,units\n"
        "2026-10-31 23:30:00,1\n2026-11-01 01:30:00,2\n2026-11-01 01:30:00,3\n"
        "2026-11-01 23:59:59,4\n2026-11-02 00:00:00,5\n"
    )
    resolved = resolve(
        ctx, range={"start": "2026-11-01", "end": "2026-11-01"}, time_zone="America/Toronto"
    )
    assert list(ctx.frame[date_mask(ctx.frame, resolved)]["units"]) == [2, 3, 4]
    last_day = resolve(ctx, range={"preset": "last_n_days", "n": 1}, time_zone="America/Toronto")
    assert (last_day.start, last_day.end) == (date(2026, 11, 2), date(2026, 11, 2))


def test_unknown_time_zone_falls_back_with_a_warning() -> None:
    ctx = dated(span(date(2026, 3, 1), date(2026, 3, 10)))
    now = datetime(2026, 3, 9, 2, 0, tzinfo=UTC)  # still 8 Mar (21:00) in Toronto
    assert FALLBACK_TIME_ZONE == "America/Toronto"
    for zone in ("Mars/Olympus_Mons", "../../etc/passwd", "America", "a" * 5000, "UTC\x00", ""):
        resolved = resolve(
            ctx, range={"preset": "full"}, anchor="today", time_zone=zone or None, now=now
        )
        assert resolved.time_zone == "America/Toronto"
        assert resolved.anchor_date == date(2026, 3, 8)
        warned = [w for w in resolved.warnings if w.code == "unknown_time_zone"]
        assert len(warned) == (1 if zone else 0)


def test_date_column_must_be_known_and_hold_dates() -> None:
    ctx = context(SALES)
    assert resolve(ctx).column == "order_date"
    with pytest.raises(ParameterError) as caught:
        resolve(ctx, column="product")
    assert_names_column(caught.value, "product")
    no_dates = context("product,units\nMug,1\n")
    with pytest.raises(ParameterError, match="which column holds the dates"):
        resolve(no_dates)
    blank = manual_context(pd.DataFrame({"day": [None, None]}), {"day": "date"})
    with pytest.raises(ParameterError, match="has no dates"):
        resolve(blank)


def test_resolved_range_is_strict_json() -> None:
    ctx = dated(span(date(2024, 1, 15), date(2024, 3, 31)))
    text = resolve(ctx, range={"preset": "year_to_date"}).model_dump_json()
    assert "NaN" not in text
    assert json.loads(text)["partial"] is True


# ----- properties -----

_PRESETS = st.sampled_from(
    [
        "full",
        "last_7_days",
        "last_30_days",
        "last_month",
        "month_to_date",
        "last_quarter",
        "year_to_date",
        "last_n_days",
    ]
)
_DAYS = st.lists(st.dates(date(2019, 1, 1), date(2030, 12, 31)), min_size=1, max_size=40)


@given(days=_DAYS, preset=_PRESETS, n=st.integers(1, 3660))
def test_every_preset_resolves_to_start_before_end_inside_the_data(
    days: list[date], preset: str, n: int
) -> None:
    ctx = dated(days)
    resolved = resolve(ctx, range={"preset": preset, "n": n if preset == "last_n_days" else None})
    assert resolved.start <= resolved.end
    if resolved.empty:
        # Only the periods before the anchor's own month or quarter can miss the data.
        assert preset in ("last_month", "last_quarter")
        assert not any(resolved.period_start <= d <= resolved.period_end for d in days)
    else:
        assert min(days) <= resolved.start <= resolved.end <= max(days)
        inside = ctx.frame[date_mask(ctx.frame, resolved)]
        assert not inside.empty
        assert all(resolved.start <= d <= resolved.end for d in inside["day"])


_NUMBERS = st.lists(st.one_of(st.none(), st.integers(-50, 50)), min_size=1, max_size=30)
_CHECKS = {
    "eq": lambda x, v: x == v,
    "neq": lambda x, v: x != v,
    "gt": lambda x, v: x > v,
    "gte": lambda x, v: x >= v,
    "lt": lambda x, v: x < v,
    "lte": lambda x, v: x <= v,
    "in": lambda x, v: x in v,
    "not_in": lambda x, v: x not in v,
    "between": lambda x, v: v[0] <= x <= v[1],
}


@given(
    values=_NUMBERS,
    op=st.sampled_from(sorted(_CHECKS)),
    a=st.integers(-60, 60),
    b=st.integers(-60, 60),
)
def test_filters_never_return_rows_that_violate_them(
    values: list[int | None], op: str, a: int, b: int
) -> None:
    frame = pd.DataFrame({"v": pd.array(values, dtype="Int64")})
    ctx = manual_context(frame, {"v": "integer"})
    raw: Any = [min(a, b), max(a, b)] if op in ("in", "not_in", "between") else a
    resolved = validate_filters([Filter(column="v", op=op, value=raw)], ctx)  # type: ignore[arg-type]
    mask = filter_mask(frame, resolved)
    kept = [x for x, keep in zip(values, mask, strict=True) if keep]
    expected = [x for x in values if x is not None and _CHECKS[op](x, raw)]
    assert kept == expected


# Spellings that differ only by case and surrounding spaces, plus a missing value.
_CITY = st.sampled_from(["Toronto", " toronto ", "TORONTO", "Ottawa", "ottawa  ", "Oslo"])
_TEXT_OPS = st.sampled_from(["eq", "neq", "in", "not_in", "contains"])


def _fold(text: str) -> str:
    return text.strip().casefold()


_TEXT_CHECKS = {
    "eq": lambda x, v: _fold(x) == _fold(v),
    "neq": lambda x, v: _fold(x) != _fold(v),
    "in": lambda x, v: _fold(x) in {_fold(i) for i in v},
    "not_in": lambda x, v: _fold(x) not in {_fold(i) for i in v},
    "contains": lambda x, v: v.casefold() in x.casefold(),
}


@given(
    values=st.lists(st.one_of(st.none(), _CITY), min_size=1, max_size=30),
    op=_TEXT_OPS,
    picked=st.lists(_CITY, min_size=1, max_size=3),
)
def test_text_filters_never_return_rows_that_violate_them(
    values: list[str | None], op: str, picked: list[str]
) -> None:
    frame = pd.DataFrame({"city": values})
    ctx = manual_context(frame, {"city": "string"})
    raw: Any = picked if op in ("in", "not_in") else picked[0]
    resolved = validate_filters([Filter(column="city", op=op, value=raw)], ctx)  # type: ignore[arg-type]
    mask = filter_mask(frame, resolved)
    kept = [x for x, keep in zip(values, mask, strict=True) if keep]
    expected = [x for x in values if x is not None and _TEXT_CHECKS[op](x, raw)]
    assert kept == expected
