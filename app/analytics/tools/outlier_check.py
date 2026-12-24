"""outlier_check: unusual periods or categories by the IQR rule (k = 1.5).

The metric is aggregated per period (grain; periods with rows only) or per category
(dimension; missing categories excluded). Q1 and Q3 use linear interpolation (pandas' default);
values below Q1 - 1.5 x IQR or above Q3 + 1.5 x IQR are flagged. Fewer than MIN_VALUES values
flag nothing and add a too_few_values warning. The rule needs numbers: min or max of a date
column is refused (422); count works on any column.

Focus (owner decision 2026-12-16): a question about one short period ("Was Nov 30 unusual?")
needs other periods to compare with. When a grain and a date range are given and the asked
period is shorter than FOCUS_DAYS days (grain day) or FOCUS_PERIODS periods (other grains),
the bounds come from the HISTORY: the HISTORY_PERIODS periods just before the asked period's
first period, without the asked days, clipped at the first date in the data (Nov 30 against
Nov 2-29; Nov 24-30 against Oct 27-Nov 23). The asked periods are flagged against them, and
so are the history's own values (flagged rows say whether they are asked). data.focus gives
the verdict for the asked period: unusual true or false, or null with a reason (no_rows: no
rows in it; no_values: rows, but none has a value of the metric; too_little_history: fewer
than MIN_HISTORY history values, with a too_few_values warning counting them;
partial_period: with grain week, month or quarter, the asked dates (clipped to the data) are
not whole periods, so their total is not comparable). The history holds whole periods only:
a first period the data covers in part is left out.
data.baseline names the history dates and how many values it has. focus.value is the asked
period's own value when it is one period with rows (left out otherwise). focus.rows_used and
baseline.rows_used count the rows of each side; row_count_used is their sum.

Rows whose value is empty are not used (fix/rows-used-blank-measures): they are left out of
every rows count, one derived_blank warning counts them (both sides of a focus together), and
a period or category whose rows all lack a value has no value, so it is not checked.
"""

from __future__ import annotations

from datetime import date, timedelta
from time import perf_counter
from typing import Any, Literal

import pandas as pd
from pydantic import Field, model_validator

from app.analytics.charts import ResultShape, choose_chart
from app.analytics.contract import ToolContext, ToolResult, ToolWarning
from app.analytics.params import (
    DateRange,
    Filters,
    Metric,
    ParameterError,
    ResolvedDateRange,
    StrictParams,
    calendar_dates,
    quoted,
)
from app.analytics.tools._common import (
    DATE_TYPES,
    Outcome,
    blank_mask,
    build_result,
    capped,
    dimension_column,
    filtered,
    grouped,
    metric_column,
    metric_fields,
    records,
    scope,
    used_rows,
    values_of,
)
from app.analytics.tools.time_series_summary import Grain, period_starts
from app.schemas.datasets import DatasetColumn

NAME = "outlier_check"
DESCRIPTION = (
    "Find unusual periods (grain) or categories (dimension) for a metric with the IQR rule "
    "(k = 1.5): values outside Q1 - 1.5 x IQR to Q3 + 1.5 x IQR are flagged, with the bounds. "
    "No agg ratio."
)
K = 1.5
MIN_VALUES = 4
FOCUS_DAYS = 28  # grain day: an asked period shorter than this is compared with its history
FOCUS_PERIODS = 4  # other grains
HISTORY_PERIODS: dict[str, int] = {"day": 28, "week": 12, "month": 12, "quarter": 8}
MIN_HISTORY: dict[str, int] = {"day": 14, "week": 4, "month": 4, "quarter": 4}


class OutlierCheckParams(StrictParams):
    metric: Metric
    grain: Grain | None = None
    dimension: str | None = Field(default=None, min_length=1, max_length=200)
    method: Literal["iqr"] = "iqr"
    filters: Filters = []
    date_range: DateRange | None = None

    @model_validator(mode="after")
    def _grain_or_dimension(self) -> OutlierCheckParams:
        if (self.grain is None) == (self.dimension is None):
            raise ValueError("give either grain or dimension")
        return self


def bounds(values: pd.Series) -> dict[str, Any]:
    q1, q3 = (float(q) for q in values.astype(float).quantile([0.25, 0.75]))
    spread = q3 - q1
    return {"q1": q1, "q3": q3, "iqr": spread, "lower": q1 - K * spread, "upper": q3 + K * spread}


def run(params: OutlierCheckParams, ctx: ToolContext) -> ToolResult:
    started = perf_counter()
    column = metric_column(ctx, params.metric)
    if params.metric.agg == "ratio":
        raise ParameterError(
            "Invalid parameters: outlier_check does not support agg ratio (unusual values of a "
            "percentage or a price per period are not computed); ask for it by period with "
            "time_series_summary, for example gross margin by month."
        )
    if column.inferred_type in DATE_TYPES and params.metric.agg in ("min", "max"):
        raise ParameterError(
            f"Invalid parameters: column {quoted(column.column_name)} is "
            f"{column.inferred_type}, so outlier_check cannot use {params.metric.agg}; it needs "
            "a numeric metric or a count."
        )
    rows = scope(ctx, params.filters, params.date_range, need_dates=params.grain is not None)
    if params.grain is not None and _is_focus(params, rows.date_range):
        assert rows.date_range is not None  # noqa: S101 - _is_focus needs one
        return _focused(params, ctx, column, rows.date_range, rows.warnings, started)
    frame = rows.frame
    if params.grain is not None:
        assert rows.date_range is not None  # noqa: S101 - need_dates resolves a range or raises
        keys = period_starts(calendar_dates(frame[rows.date_range.column]), params.grain)
        grouping: dict[str, Any] = {"grain": params.grain}
    else:
        keys = frame[dimension_column(ctx, params.dimension or "").column_name]
        grouping = {"dimension": params.dimension}
    used = used_rows(frame, column, params.metric.agg, rows.warnings)
    table = grouped(frame, values_of(frame, column), keys, params.metric.agg, used=used.mask)
    table = table[table["key"].notna() & table["value"].notna()]
    if params.grain is not None:
        table = table.sort_values("key", kind="stable")
    warnings = list(used.warnings)
    limits: dict[str, Any] | None = None
    table = table.assign(outlier=False, direction=None)
    if len(table) < MIN_VALUES:
        warnings.append(ToolWarning(code="too_few_values", count=len(table)))
    else:
        limits = bounds(table["value"])
        values = table["value"].astype(float)
        table["direction"] = [
            "high" if v > limits["upper"] else "low" if v < limits["lower"] else None
            for v in values
        ]
        table["outlier"] = table["direction"].notna()
    flagged = table[table["outlier"]].drop(columns="outlier")
    checked = len(table)
    table = capped(table, warnings)
    shape: ResultShape = "time_series" if params.grain is not None else "categories"
    out = Outcome(
        data={
            "bounds": limits,
            "k": K,
            "flagged": records(flagged),
            "values": records(table.drop(columns="direction")),
            "values_checked": checked,
        },
        rows_used=used.count,
        scope_rows=len(frame),
        chart=choose_chart(shape, categories=checked, x="key", y="value"),
        grouping=grouping,
        date_range=rows.date_range,
        **metric_fields(params, column),
        warnings=warnings,
    )
    return build_result(NAME, ctx, started, out)


# ----- focus: one short asked period against the history before it -----


def _starts(first: date, last: date, grain: Grain) -> list[date]:
    """The first day of each period of grain that the dates first..last touch."""
    days = pd.Series(pd.date_range(first, last, freq="D"))
    return sorted({d.date() for d in period_starts(days, grain)})


def _is_focus(params: OutlierCheckParams, resolved: ResolvedDateRange | None) -> bool:
    if params.date_range is None or params.date_range.preset == "full" or resolved is None:
        return False
    grain = params.grain or "day"
    if grain == "day":
        return (resolved.period_end - resolved.period_start).days + 1 < FOCUS_DAYS
    return len(_starts(resolved.period_start, resolved.period_end, grain)) < FOCUS_PERIODS


def _history(resolved: ResolvedDateRange, grain: Grain) -> tuple[date, date] | None:
    """The HISTORY_PERIODS periods before the asked period's first, clipped to the data."""
    first = _starts(resolved.period_start, resolved.period_start, grain)[0]
    count = HISTORY_PERIODS[grain]
    if grain == "day":
        start = first - timedelta(days=count)
    elif grain == "week":
        start = first - timedelta(weeks=count)
    else:
        months = count * (3 if grain == "quarter" else 1)
        start = (pd.Timestamp(first) - pd.DateOffset(months=months)).date()
    end = first - timedelta(days=1)
    if resolved.data_start > start:
        # Whole periods only: a first period the data covers in part would look low.
        start = _starts(resolved.data_start, resolved.data_start, grain)[0]
        if grain != "day" and start < resolved.data_start:
            start = _next_start(start, grain)
    return (start, end) if start <= end else None


def _next_start(start: date, grain: Grain) -> date:
    if grain == "week":
        return start + timedelta(weeks=1)
    months = 3 if grain == "quarter" else 1
    next_start: date = (pd.Timestamp(start) + pd.DateOffset(months=months)).date()
    return next_start


def _whole(start: date, end: date, grain: Grain) -> bool:
    """Whether start..end is made of whole periods of grain (any days are whole days)."""
    if grain == "day":
        return True
    first = _starts(start, start, grain)[0]
    last_end = _next_start(_starts(end, end, grain)[0], grain) - timedelta(days=1)
    return first == start and last_end == end


def _per_period(
    ctx: ToolContext,
    params: OutlierCheckParams,
    column: DatasetColumn,
    date_name: str,
    period: tuple[date, date],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The metric per period of grain for the filtered rows inside period (periods whose rows
    all lack a value left out), and those rows."""
    frame = filtered(ctx, params.filters)
    days = calendar_dates(frame[date_name])
    inside = (days >= pd.Timestamp(period[0])) & (days <= pd.Timestamp(period[1]))
    frame = frame[inside.fillna(False).to_numpy(dtype=bool)]
    keys = period_starts(calendar_dates(frame[date_name]), params.grain or "day")
    table = grouped(frame, values_of(frame, column), keys, params.metric.agg)
    table = table[table["key"].notna() & table["value"].notna()]
    return table.sort_values("key", kind="stable"), frame


def _focused(
    params: OutlierCheckParams,
    ctx: ToolContext,
    column: DatasetColumn,
    resolved: ResolvedDateRange,
    warnings: list[ToolWarning],
    started: float,
) -> ToolResult:
    grain: Grain = params.grain or "day"
    name = resolved.column
    asked, asked_rows = _per_period(ctx, params, column, name, (resolved.start, resolved.end))
    if resolved.empty:
        asked, asked_rows = asked.iloc[0:0], asked_rows.iloc[0:0]
    window = _history(resolved, grain)
    history, history_rows = (
        _per_period(ctx, params, column, name, window)
        if window
        else (asked.iloc[0:0], asked_rows.iloc[0:0])
    )
    # The history ends before the asked period's first period: no row is on both sides, so
    # one derived_blank counts each blank row once and agrees with the two rows_used counts.
    agg = params.metric.agg
    used = used_rows(pd.concat([asked_rows, history_rows]), column, agg, warnings)
    asked_used = int((~blank_mask(asked_rows, column, agg)).sum())
    history_used = int((~blank_mask(history_rows, column, agg)).sum())
    warnings = list(used.warnings)
    limits: dict[str, Any] | None = None
    if len(history) >= MIN_HISTORY[grain]:
        limits = bounds(history["value"])
    else:
        warnings.append(ToolWarning(code="too_few_values", count=len(history)))
    table = pd.concat(
        [history.assign(asked=False), asked.assign(asked=True)], ignore_index=True
    ).assign(direction=None)
    if limits is not None:
        table["direction"] = [
            "high" if v > limits["upper"] else "low" if v < limits["lower"] else None
            for v in table["value"].astype(float)
        ]
    flagged = table[table["direction"].notna()][["key", "value", "direction", "asked"]]
    if asked_rows.empty:
        unusual, reason = None, "no_rows"
    elif asked.empty:  # rows, but none has a value: not available, never "not unusual"
        unusual, reason = None, "no_values"
    elif not _whole(resolved.start, resolved.end, grain):
        # Part of a week, month or quarter is not comparable with whole ones (code review).
        unusual, reason = None, "partial_period"
    elif limits is None:
        unusual, reason = None, "too_little_history"
    else:
        unusual, reason = bool(flagged["asked"].any()), None
    asked_starts = _starts(resolved.period_start, resolved.period_end, grain)
    focus: dict[str, Any] = {
        "start": resolved.start,
        "end": resolved.end,
        "unusual": unusual,
        "reason": reason,
        "periods_asked": len(asked_starts),
        "periods_checked": len(asked),
        "rows_used": asked_used,  # rows in the asked period only (row_count_used adds both)
    }
    if len(asked_starts) == 1 and len(asked) == 1:
        # One asked period with rows: its own value, so an answer may quote it (owner review).
        focus["value"] = float(asked["value"].iloc[0])
    values = capped(table[["key", "value"]], warnings)
    out = Outcome(
        data={
            "bounds": limits,
            "k": K,
            "flagged": records(flagged),
            "values": records(values),
            "values_checked": len(table),
            "focus": focus,
            "baseline": {
                "start": window[0] if window else None,
                "end": window[1] if window else None,
                "n": len(history),
                "rows_used": history_used,
            },
        },
        rows_used=asked_used + history_used,
        scope_rows=len(asked_rows) + len(history_rows),
        chart=choose_chart("time_series", categories=len(table), x="key", y="value"),
        grouping={"grain": grain},
        date_range=resolved,
        **metric_fields(params, column),
        warnings=warnings,
    )
    return build_result(NAME, ctx, started, out)
