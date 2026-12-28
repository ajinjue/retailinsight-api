"""Shared steps of the analytical tools: scoping rows, aggregating, grouping, building results."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Protocol, TypedDict

import numpy as np
import pandas as pd

from app.analytics.charts import ChartSpec
from app.analytics.contract import (
    MAX_RESULT_ROWS,
    ToolContext,
    ToolResult,
    ToolWarning,
    json_safe,
    param_warnings,
    unit_for,
)
from app.analytics.params import (
    DateRange,
    Filter,
    Metric,
    ParameterError,
    PeriodOutsideDataError,
    ResolvedDateRange,
    apply_filters,
    calendar_dates,
    date_column,
    date_mask,
    effective_role,
    quoted,
    resolve_date_range,
    validate_filters,
    validate_metric,
)
from app.analytics.ratios import (
    OPPOSITE_SIGNS,
    ZERO_QUANTITY,
    kept_rows,
    numbers,
    ratio_sides,
    ratio_spec,
    ratio_value,
    unit_price_excluded,
)
from app.schemas.datasets import DatasetColumn

NUMERIC = frozenset({"integer", "decimal"})
DATE_TYPES = frozenset({"date", "datetime"})
DIMENSION_TYPES = frozenset({"category", "string", "boolean", "integer", "date"})
# Aggregations whose value over no rows is 0 (the others are None): see aggregate().
ZERO_WHEN_EMPTY = frozenset({"sum", "count", "count_distinct"})
_PANDAS_AGG = {
    "sum": "sum",
    "mean": "mean",
    "median": "median",
    "min": "min",
    "max": "max",
    "count": "count",
    "count_distinct": "nunique",
}


@dataclass
class Scope:
    """The rows a tool works on after filters and the date range."""

    frame: pd.DataFrame
    date_range: ResolvedDateRange | None
    warnings: list[ToolWarning] = field(default_factory=list)


def resolve_range(
    ctx: ToolContext,
    date_range: DateRange | None,
    *,
    required: bool = False,
    allow_outside: bool = False,
) -> ResolvedDateRange | None:
    """The resolved range; without one, the full data range if the dataset has a date column.

    A period wholly outside the data raises PeriodOutsideDataError (TD-057), unless
    allow_outside (compare_periods checks both of its periods together, refuse_outside).
    """
    if date_range is None and not required:
        try:
            date_column(ctx.data)
        except ParameterError:
            return None
    resolved = resolve_date_range(
        date_range,
        ctx.data,
        anchor=ctx.anchor,
        time_zone=ctx.time_zone,
        now=ctx.today if ctx.today is not None else ctx.now,
    )
    if not allow_outside:
        refuse_outside(resolved)
    return resolved


def refuse_outside(*ranges: ResolvedDateRange) -> None:
    """Raise PeriodOutsideDataError naming every range that lies wholly outside the data."""
    outside = [r for r in ranges if r.outside_data]
    if outside:
        first = outside[0]
        periods = dict.fromkeys((r.period_start, r.period_end) for r in outside)  # each once
        raise PeriodOutsideDataError(list(periods), first.data_start, first.data_end)


def filtered(ctx: ToolContext, filters: Sequence[Filter]) -> pd.DataFrame:
    """The rows matching the validated filters (no date range applied)."""
    return apply_filters(ctx.frame, validate_filters(filters, ctx.data, time_zone=ctx.time_zone))


def in_range(frame: pd.DataFrame, resolved: ResolvedDateRange) -> Scope:
    """The rows of frame inside the resolved date range, with the range's warnings."""
    return Scope(frame[date_mask(frame, resolved)], resolved, param_warnings(resolved.warnings))


def asks_a_period(date_range: DateRange | None) -> bool:
    """Whether the question names a period: any range except none or the "full" preset."""
    return date_range is not None and date_range.preset != "full"


def undated_rows(
    frame: pd.DataFrame, resolved: ResolvedDateRange, *, included: bool
) -> list[ToolWarning]:
    """An undated_rows warning counting frame's rows without a date (none when there are
    none). frame is the rows after the question's filters, before the date range."""
    count = int(calendar_dates(frame[resolved.column]).isna().sum())
    if not count:
        return []
    return [
        ToolWarning(code="undated_rows", column=resolved.column, count=count, included=included)
    ]


def scope(
    ctx: ToolContext,
    filters: Sequence[Filter],
    date_range: DateRange | None,
    *,
    need_dates: bool = False,
) -> Scope:
    """The rows a tool works on. Without a period (no range, or the "full" preset) a tool that
    does not need dates uses every filtered row, those without a date too; otherwise rows
    without a date are left out. Either way an undated_rows warning counts them."""
    frame = filtered(ctx, filters)
    resolved = resolve_range(ctx, date_range, required=need_dates)
    if resolved is None:
        return Scope(frame, None, [])
    if not need_dates and not asks_a_period(date_range):
        warnings = param_warnings(resolved.warnings)
        return Scope(frame, resolved, warnings + undated_rows(frame, resolved, included=True))
    rows = in_range(frame, resolved)
    rows.warnings.extend(undated_rows(frame, resolved, included=False))
    return rows


def metric_column(ctx: ToolContext, metric: Metric) -> DatasetColumn:
    validate_metric(metric, ctx.data)
    return ctx.data.column(metric.column)


def dimension_column(ctx: ToolContext, name: str) -> DatasetColumn:
    column = ctx.data.column(name)
    if column.inferred_type not in DIMENSION_TYPES:
        raise ParameterError(
            f"Invalid parameters: column {quoted(name)} is {column.inferred_type}, so it cannot "
            "be used to group rows."
        )
    return column


def values_of(frame: pd.DataFrame, column: DatasetColumn) -> pd.Series:
    """The column ready to aggregate: numbers without NaN or infinity; whole numbers exact."""
    series = frame[column.column_name]
    if column.inferred_type == "integer":
        return series.astype("Int64")
    if column.inferred_type == "decimal":
        numbers = pd.to_numeric(series, errors="coerce").astype(float)
        return numbers.where(np.isfinite(numbers))
    if column.inferred_type in DATE_TYPES:
        return pd.to_datetime(series, errors="coerce")
    return series


def metric_values(frame: pd.DataFrame, column: DatasetColumn, agg: str) -> Any:
    """What an aggregation reads: the column's values, or for ratio the numerator and the
    denominator per row (num, den; NaN on both sides where the row is left out)."""
    if agg != "ratio":
        return values_of(frame, column)
    spec = ratio_spec(column.derivation)
    assert spec is not None  # noqa: S101 - validate_metric refuses ratio otherwise
    sides = ratio_sides(frame, spec)
    sides.attrs["rule"] = spec.rule
    return sides


def _ratio(sides: pd.DataFrame) -> Any:
    num, den = sides["num"].dropna(), sides["den"].dropna()
    return json_safe(ratio_value(float(num.sum()), float(den.sum()), sides.attrs["rule"]))


def aggregate(series: Any, agg: str) -> Any:
    """One value; mean, median, min and max of no values are None, and so is the sum of rows
    that all lack a value (a sum over no rows and counts are 0);
    ratio is the total of the numerator / the total of the denominator (None without one)."""
    if agg == "ratio":
        return _ratio(series)
    if agg == "count":
        return int(series.notna().sum())
    if agg == "count_distinct":
        return int(series.nunique(dropna=True))
    present = series.dropna()
    if present.empty:  # a sum over no rows: 0; rows without a value: empty, never a made-up 0
        return 0 if agg == "sum" and series.empty else None
    return json_safe(getattr(present, agg)())


def grouped(
    frame: pd.DataFrame, values: Any, keys: pd.Series, agg: str, *, used: pd.Series | None = None
) -> pd.DataFrame:
    """Per key (missing keys form one group): the aggregated value and the number of rows.
    ratio: each group's total of the numerator / its total of the denominator. used (from
    used_rows) leaves the derived_blank rows out of each group's rows; a group whose rows are
    all left out stays, with 0 rows and an empty value (also for sum)."""
    if frame.empty:
        return pd.DataFrame({"key": [], "value": [], "rows": []})
    counted = (used if used is not None else pd.Series(True, index=frame.index)).astype(int)
    rows = counted.groupby(keys, dropna=False, sort=False).sum()
    if agg == "ratio":
        sums = values[["num", "den"]].groupby(keys, dropna=False, sort=False)
        totals = sums.sum(min_count=1)
        rule = values.attrs["rule"]
        value = [
            ratio_value(float(n), float(d), rule) if pd.notna(n) and pd.notna(d) else None
            for n, d in zip(totals["num"], totals["den"], strict=True)
        ]
        table = pd.DataFrame(
            {"value": pd.Series(value, index=totals.index, dtype=object), "rows": rows}
        )
        return table.reset_index(names="key")
    groups = values.groupby(keys, dropna=False, sort=False)
    value = groups.sum(min_count=1) if agg == "sum" else groups.agg(_PANDAS_AGG[agg])
    return pd.DataFrame({"value": value, "rows": rows}).reset_index(names="key")


def sort_groups(table: pd.DataFrame, *, descending: bool) -> pd.DataFrame:
    """By value (missing last), ties by key text, so the order is deterministic."""
    ordered = table.assign(_key=table["key"].map(lambda k: "" if k is None else str(k)))
    ordered = ordered.sort_values(
        ["value", "_key"], ascending=[not descending, True], na_position="last", kind="stable"
    )
    return ordered.drop(columns="_key").reset_index(drop=True)


def capped(table: pd.DataFrame, warnings: list[ToolWarning]) -> pd.DataFrame:
    """The first MAX_RESULT_ROWS rows (PRD 10.4), adding a truncated warning with the full count."""
    if len(table) <= MAX_RESULT_ROWS:
        return table
    warnings.append(ToolWarning(code="truncated", count=len(table)))
    return table.head(MAX_RESULT_ROWS)


def records(table: pd.DataFrame) -> list[dict[str, Any]]:
    return [json_safe(row) for row in table.to_dict(orient="records")]


def unit_of(column: DatasetColumn, agg: str) -> Any:
    spec = ratio_spec(column.derivation if column.is_derived else None)
    if spec is not None and spec.rule == "margin" and agg not in ("count", "count_distinct"):
        return "percent"  # gross_margin_pct holds percentages, and so does its ratio
    return unit_for(effective_role(column), agg)


def _inputs(column: DatasetColumn) -> dict[str, Any] | None:
    """The inputs of a column added by Enrich (None for any other column)."""
    inputs = (column.derivation or {}).get("inputs") if column.is_derived else None
    return inputs if isinstance(inputs, dict) else None


def blank_mask(frame: pd.DataFrame, column: DatasetColumn, agg: str) -> pd.Series:
    """The rows of frame a measure leaves out because its value is empty: for a money column
    added by Enrich an empty input (for unit price also a zero quantity or opposite signs);
    for any other integer or decimal column an empty value (fix/rows-used-blank-measures).
    All False for counts, value bands and dates (TD-090)."""
    derivation = column.derivation if column.is_derived else None
    inputs = _inputs(column)
    if agg in ("count", "count_distinct") or frame.empty:
        return pd.Series(False, index=frame.index)
    if inputs is None:
        if column.inferred_type not in NUMERIC:
            return pd.Series(False, index=frame.index)
        return values_of(frame, column).isna().astype(bool)
    if "value" in inputs:  # value bands are not a measure
        return pd.Series(False, index=frame.index)
    spec = ratio_spec(derivation)
    if agg == "ratio" and spec is not None:
        return ~kept_rows(
            numbers(frame[spec.numerator]), numbers(frame[spec.denominator]), spec.rule
        )
    return numbers(frame[column.column_name]).isna()


def blank_derived(frame: pd.DataFrame, column: DatasetColumn, agg: str) -> list[ToolWarning]:
    """derived_blank: rows of the scope that blank_mask leaves out, with the reasons by input
    for a column added by Enrich (none for another column: its own value is empty). None when
    there are none."""
    left_out = blank_mask(frame, column, agg)
    count = int(left_out.sum())
    if not count:
        return []
    inputs = _inputs(column)
    if inputs is None:
        return [ToolWarning(code="derived_blank", column=column.column_name, count=count)]
    rows = frame[left_out]
    reasons = {
        name: int(rows[name].isna().sum())
        for name in dict.fromkeys(str(v) for v in inputs.values())
        if name in rows.columns and rows[name].isna().any()
    }
    if "quantity" in inputs and "revenue" in inputs:
        units, sales = numbers(rows[inputs["quantity"]]), numbers(rows[inputs["revenue"]])
        zero = int((units == 0).sum())
        opposite = int((unit_price_excluded(sales, units) & (units != 0)).sum())
        reasons |= {k: n for k, n in ((ZERO_QUANTITY, zero), (OPPOSITE_SIGNS, opposite)) if n}
    return [
        ToolWarning(code="derived_blank", column=column.column_name, count=count, reasons=reasons)
    ]


@dataclass
class UsedRows:
    """The scope's rows that a metric actually uses: all but the derived_blank ones (rows
    whose value, or an input of it, is empty)."""

    mask: pd.Series  # True for the rows used
    warnings: list[ToolWarning]

    @property
    def count(self) -> int:
        return int(self.mask.sum())


def used_rows(
    frame: pd.DataFrame, column: DatasetColumn, agg: str, warnings: Sequence[ToolWarning] = ()
) -> UsedRows:
    """The rows of frame the metric uses, and the scope warnings followed by derived_blank.

    Each row is counted once: an undated_rows warning that counts rows in (included) counts
    only the undated rows that are used, so a row both undated and blank is in neither count
    (owner decision 2026-12-24)."""
    left_out = blank_mask(frame, column, agg)
    settled: list[ToolWarning] = []
    for warning in warnings:
        if warning.code == "undated_rows" and warning.included and left_out.any():
            assert warning.column is not None  # noqa: S101 - undated_rows names the date column
            count = int(calendar_dates(frame.loc[~left_out, warning.column]).isna().sum())
            if not count:
                continue
            warning = warning.model_copy(update={"count": count})
        settled.append(warning)
    return UsedRows(~left_out, [*settled, *blank_derived(frame, column, agg)])


@dataclass
class Outcome:
    """What a tool computed; build_result adds the contract's bookkeeping fields."""

    data: Any
    rows_used: int
    chart: ChartSpec
    # The rows in scope, when some are not used (derived_blank): the status follows the scope,
    # so a scope whose rows are all blank keeps its answer and caveat.
    scope_rows: int | None = None
    metric: Metric | None = None
    filters: Sequence[Filter] = ()
    grouping: dict[str, Any] | None = None
    date_range: ResolvedDateRange | None = None
    unit: Any = None
    warnings: Sequence[ToolWarning] = ()


class MetricParams(Protocol):
    """The parameters every metric tool has."""

    @property
    def metric(self) -> Metric: ...

    @property
    def filters(self) -> Sequence[Filter]: ...


class MetricFields(TypedDict):
    metric: Metric
    filters: Sequence[Filter]
    unit: Any


def metric_fields(params: MetricParams, column: DatasetColumn) -> MetricFields:
    """The Outcome fields every metric tool derives the same way: Outcome(..., **these)."""
    return {
        "metric": params.metric,
        "filters": params.filters,
        "unit": unit_of(column, params.metric.agg),
    }


def build_result(tool_name: str, ctx: ToolContext, started: float, out: Outcome) -> ToolResult:
    return ToolResult(
        status="ok" if (out.rows_used if out.scope_rows is None else out.scope_rows) else "empty",
        tool_name=tool_name,
        dataset_id=ctx.dataset_id,
        dataset_version_id=ctx.version_id,
        metric=out.metric,
        filters=list(out.filters),
        grouping=json_safe(out.grouping) if out.grouping is not None else None,
        date_range=out.date_range,
        anchor_date=out.date_range.anchor_date if out.date_range is not None else None,
        data=json_safe(out.data),
        row_count_used=out.rows_used,
        unit=out.unit,
        warnings=list(out.warnings),
        chart_spec=out.chart,
        executed_at=ctx.clock(),
        duration_ms=int((perf_counter() - started) * 1000),
    )
