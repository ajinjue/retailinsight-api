"""Tool parameters and their dataset-aware validation (PRD 10.4) and date anchoring (PRD 10.5).

Pure functions: the caller passes the dataset's columns and DataFrame (DatasetContext); nothing
here does I/O. Every refusal is a ParameterError (422 invalid_parameters in the Appendix C
shape) whose message names the column. Warnings are structured (ParamWarning): user-facing text
and date formatting belong to app/presentation.

Date presets work on calendar dates, so a daylight-saving change cannot shift a period. They
resolve against the anchor date: by default the latest date in the dataset's date column, or
today in the business time zone. An unknown time zone falls back to FALLBACK_TIME_ZONE
(America/Toronto, the database default for business_profiles.timezone) with a warning.

Text filters (category and string columns) ignore case and surrounding spaces: eq, neq, in and
not_in compare trimmed, case-folded values, so "toronto" matches "Toronto" and " Toronto ";
contains is a case-insensitive literal. Missing values never match any filter.
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from app.analytics.blank import blank_labels
from app.analytics.ratios import ratio_spec
from app.errors import InvalidParametersError
from app.schemas.datasets import ColumnRole, DatasetColumn

MAX_FILTERS = 5
MAX_LIST_VALUES = 100
MAX_LAST_N_DAYS = 3660
FALLBACK_TIME_ZONE = "America/Toronto"  # the business_profiles.timezone default
_NAME_IN_MESSAGE = 100
# Control, format, surrogate and line/paragraph separator characters never reach a message.
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})

Agg = Literal["sum", "mean", "median", "count", "count_distinct", "min", "max", "ratio"]
FilterOp = Literal["eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte", "between", "contains"]
Preset = Literal[
    "full",
    "last_7_days",
    "last_30_days",
    "last_month",
    "month_to_date",
    "last_quarter",
    "year_to_date",
    "last_n_days",
]
AnchorMode = Literal["data", "today"]
FilterScalar = StrictBool | int | float | str

_NUMERIC = frozenset({"integer", "decimal"})
_DATES = frozenset({"date", "datetime"})
_TEXT = frozenset({"category", "string"})
_ORDERED = _NUMERIC | _DATES
_COUNTS = frozenset({"count", "count_distinct"})
_LIST_OPS = frozenset({"in", "not_in"})
# Ops that would select the blank group's rows; neq and not_in on its label already leave
# those rows out (a missing value never matches), so they run as asked.
_SELECTING_OPS = frozenset({"eq", "in", "contains"})
_RANGE_OPS = frozenset({"gt", "gte", "lt", "lte", "between"})
_TO_DATE = frozenset({"month_to_date", "year_to_date"})


class ParameterError(InvalidParametersError):
    """Parameters that do not fit the dataset; the message names the column."""


class BlankLabelFilterError(ParameterError):
    """A text filter names the blank group's label ("(no category)", "(non renseigné)"),
    which no row holds: rows without a value cannot be selected yet (TD-078). Callers answer
    it themselves rather than computing over no rows (never $0 or "no rows")."""

    def __init__(self, column: str) -> None:
        self.column = column
        super().__init__(
            f"Invalid parameters: column {quoted(column)} has no value in the rows that a "
            "blank label stands for, so they cannot be selected with a filter."
        )


class PeriodOutsideDataError(ParameterError):
    """A requested period lies wholly before the first or after the last date in the data
    (TD-057): no number is computed for it, not even 0.

    Locale-free like every tool: callers turn it into the user's language
    (app/presentation/templates.outside_data_text). periods lists each period that is
    outside (one, or both of a comparison), as inclusive (start, end) calendar dates.
    """

    def __init__(
        self, periods: Sequence[tuple[date, date]], data_start: date, data_end: date
    ) -> None:
        self.periods = tuple(periods)
        self.data_start = data_start
        self.data_end = data_end
        named = "; ".join(f"{start.isoformat()} to {end.isoformat()}" for start, end in periods)
        super().__init__(
            f"Invalid parameters: there is no data for {named}. The data covers "
            f"{data_start.isoformat()} to {data_end.isoformat()}."
        )


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


StrictParams = _Strict  # base for each tool's parameter model: extra fields are refused


class Metric(_Strict):
    column: str = Field(min_length=1, max_length=200)
    agg: Agg


class Filter(_Strict):
    column: str = Field(min_length=1, max_length=200)
    op: FilterOp
    value: FilterScalar | Annotated[list[FilterScalar], Field(max_length=MAX_LIST_VALUES)]

    @model_validator(mode="after")
    def _value_matches_op(self) -> Filter:
        is_list = isinstance(self.value, list)
        if self.op in _LIST_OPS and not (is_list and self.value):
            raise ValueError(f"{self.op} needs a non-empty list of values")
        if self.op == "between" and not (is_list and len(self.value) == 2):  # type: ignore[arg-type]
            raise ValueError("between needs a list of two values [low, high]")
        if self.op not in _LIST_OPS and self.op != "between" and is_list:
            raise ValueError(f"{self.op} needs a single value")
        return self


Filters = Annotated[list[Filter], Field(max_length=MAX_FILTERS)]


class DateRange(_Strict):
    """Either explicit inclusive dates {start, end} or a preset (n only for last_n_days)."""

    start: date | None = None
    end: date | None = None
    preset: Preset | None = None
    n: int | None = Field(default=None, ge=1, le=MAX_LAST_N_DAYS)

    @model_validator(mode="after")
    def _one_form(self) -> DateRange:
        explicit = self.start is not None or self.end is not None
        if explicit == (self.preset is not None):
            raise ValueError("give either start and end, or a preset")
        if explicit and (self.start is None or self.end is None):
            raise ValueError("start and end are both needed")
        if self.start is not None and self.end is not None and self.start > self.end:
            raise ValueError("start must not be after end")
        if (self.preset == "last_n_days") != (self.n is not None):
            raise ValueError("n is needed with last_n_days and only there")
        return self


class ParamWarning(_Strict):
    code: Literal["partial_period", "empty_period", "unknown_time_zone"]
    column: str | None = None
    start: date | None = None
    end: date | None = None
    time_zone: str | None = None


class ResolvedDateRange(_Strict):
    """The inclusive dates to analyse; period_* is the calendar period before clipping."""

    column: str
    anchor: AnchorMode
    anchor_date: date
    preset: Preset | None
    period_start: date
    period_end: date
    start: date
    end: date
    data_start: date
    data_end: date
    partial: bool  # the period is unfinished or only partly covered by the data
    empty: bool  # no data at all in the period
    time_zone: str
    warnings: list[ParamWarning] = []

    @property
    def outside_data(self) -> bool:
        """The period lies wholly before the first or wholly after the last date in the data.
        A gap inside the data, or a period partly covered, is not outside."""
        return self.period_end < self.data_start or self.period_start > self.data_end


@dataclass(frozen=True)
class StaleColumn:
    """A calendar column built for another place than the business profile's current one
    (resolved codes: country, region; now None when the profile's country is missing or not
    recognised)."""

    column: str
    built_for: tuple[str, str | None]
    now: tuple[str, str | None] | None
    # now None because the profile's region is not recognised for this country (the country
    # itself is fine): the reply asks to fix the province or state, not the country.
    region_unknown_in: str | None = None
    # "source": a money or band column read from a column whose role has changed since (the
    # owner changed roles in Columns); source is that column and role the one it was read for.
    kind: Literal["place", "source"] = "place"
    source: str | None = None
    role: str | None = None


class StaleColumnError(ParameterError):
    """A new question uses a stale calendar column: no number is computed, the app answers
    itself (app/presentation/templates.stale_text) and the user refreshes it in Enrich. Only
    the question flow sets DatasetContext.stale; re-running a saved answer (an export) on its
    own version never raises it."""

    def __init__(self, stale: StaleColumn) -> None:
        self.stale = stale
        reason = (
            f"was read from column {quoted(stale.source or '')} as the {stale.role} column, "
            "and the column roles have changed since; run Enrich again"
            if stale.kind == "source"
            else "was built for another business country or region; refresh calendar features "
            "in Enrich"
        )
        super().__init__(f"Invalid parameters: column {quoted(stale.column)} {reason}.")


@dataclass(frozen=True)
class DatasetContext:
    """What validation needs: the version's columns (with roles) and its typed DataFrame.
    stale: calendar columns a new question may not use (set by the question flow only)."""

    columns: Sequence[DatasetColumn]
    frame: pd.DataFrame
    stale: Mapping[str, StaleColumn] = field(default_factory=dict)

    def column(self, name: str) -> DatasetColumn:
        for column in self.columns:
            if column.column_name == name and name in self.frame.columns:
                if name in self.stale:
                    raise StaleColumnError(self.stale[name])
                return column
        raise ParameterError(f"Invalid parameters: column {quoted(name)} is not in this dataset.")


@dataclass(frozen=True)
class ResolvedFilter:
    column: str
    op: FilterOp
    inferred_type: str
    value: Any  # coerced to the column type; a tuple for in, not_in and between


@dataclass(frozen=True)
class CalendarDay:
    """A date-only filter value on a datetime column: the whole day, from start to the next
    midnight, in local business time (datetime columns hold local business times)."""

    start: pd.Timestamp

    @property
    def end(self) -> pd.Timestamp:
        """The first instant after the day (exclusive)."""
        end: pd.Timestamp = self.start + pd.Timedelta(days=1)
        return end


def _first_instant(value: Any) -> Any:
    return value.start if isinstance(value, CalendarDay) else value


def quoted(name: str) -> str:
    """A column name safe to put in a message: no control characters, capped."""
    visible = "".join(ch for ch in name if unicodedata.category(ch) not in _HIDDEN)
    return f"'{visible[:_NAME_IN_MESSAGE]}'"


def effective_role(column: DatasetColumn) -> ColumnRole | None:
    """The confirmed role, or the suggestion when it needs no confirmation."""
    if column.confirmed_role is not None:
        return column.confirmed_role
    return None if column.needs_confirmation else column.suggested_role


# ----- metrics -----


def validate_metric(
    metric: Metric, ctx: DatasetContext, *, roles: frozenset[ColumnRole] = frozenset()
) -> Metric:
    """Check the column, its type for the aggregation and, if given, its role."""
    column = ctx.column(metric.column)
    name = quoted(column.column_name)
    if metric.agg in _COUNTS:
        return metric
    _check_ratio(metric, column, ctx)
    allowed = _ORDERED if metric.agg in ("min", "max") else _NUMERIC
    if column.inferred_type not in allowed:
        raise ParameterError(
            f"Invalid parameters: column {name} is {column.inferred_type}, so it cannot be "
            f"used with {metric.agg}."
        )
    if roles:
        role = effective_role(column)
        wanted = ", ".join(sorted(roles))
        if role is None and column.suggested_role in roles:
            raise ParameterError(
                f"Invalid parameters: confirm the role of column {name} ({wanted}) first."
            )
        if role not in roles:
            raise ParameterError(
                f"Invalid parameters: column {name} needs the role {wanted}, not {role or 'none'}."
            )
    return metric


def _check_ratio(metric: Metric, column: DatasetColumn, ctx: DatasetContext) -> None:
    """ratio only on a ratio column added by Enrich (gross_margin_pct, unit_price_calc), whose two
    columns are present; on such a column, a sum or an average of the row values is refused
    (owner decision 2026-12-23: the gross margin of a group is its total gross profit / its total
    base)."""
    spec = ratio_spec(column.derivation if column.is_derived else None)
    name = quoted(column.column_name)
    if metric.agg == "ratio":
        if spec is None:
            raise ParameterError(
                f"Invalid parameters: column {name} is not a ratio; agg ratio works only on a "
                "ratio column added by Enrich (such as gross_margin_pct or unit_price_calc)."
            )
        for side in (spec.numerator, spec.denominator):
            ctx.column(side)  # 422 when it is gone (or stale)
        return
    if spec is not None and metric.agg in ("sum", "mean"):
        raise ParameterError(
            f"Invalid parameters: column {name} is a ratio; use agg ratio (the total of "
            f"{quoted(spec.numerator)} divided by the total of {quoted(spec.denominator)}), "
            "never a sum or an average of its row values."
        )


# ----- filters -----


def _finite_number(value: FilterScalar, name: str) -> float:
    if isinstance(value, bool):
        raise ParameterError(f"Invalid parameters: column {name} needs numbers, not true/false.")
    try:
        number = float(value.strip()) if isinstance(value, str) else float(value)
    except (ValueError, OverflowError) as exc:  # OverflowError: an integer beyond float
        raise ParameterError(f"Invalid parameters: column {name} needs numbers.") from exc
    if not math.isfinite(number):
        raise ParameterError(f"Invalid parameters: column {name} needs finite numbers.")
    return number


def _date_value(value: FilterScalar, name: str) -> pd.Timestamp:
    if isinstance(value, str):
        try:
            return pd.Timestamp(date.fromisoformat(value.strip()))
        except ValueError:
            pass
    raise ParameterError(f"Invalid parameters: column {name} needs dates as YYYY-MM-DD.")


def _datetime_value(value: FilterScalar, name: str, zone: ZoneInfo) -> pd.Timestamp | CalendarDay:
    if isinstance(value, str):
        text = value.strip()
        try:  # a date without a time means that whole calendar day
            return CalendarDay(pd.Timestamp(date.fromisoformat(text)))
        except ValueError:
            pass
        try:
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is not None:  # data times are local business times
                parsed = parsed.astimezone(zone).replace(tzinfo=None)
            return pd.Timestamp(parsed)
        # OverflowError: astimezone past year 1 or 9999 (for example 0001-01-01T00:00+14:00).
        except (ValueError, OverflowError):
            pass
    raise ParameterError(
        f"Invalid parameters: column {name} needs dates as YYYY-MM-DD or date-times as "
        "YYYY-MM-DD HH:MM:SS."
    )


def _boolean_value(value: FilterScalar, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().casefold() in ("true", "false"):
        return value.strip().casefold() == "true"
    raise ParameterError(f"Invalid parameters: column {name} needs true or false.")


def _text_value(value: FilterScalar, name: str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and not math.isfinite(value):
        raise ParameterError(f"Invalid parameters: column {name} needs text values.")
    return value if isinstance(value, str) else str(value)


def _fold(text: str, op: FilterOp) -> str:
    """Text as text filters compare it: case-folded, and trimmed except for contains."""
    return text.casefold() if op == "contains" else text.strip().casefold()


def _coerce(value: FilterScalar, column: DatasetColumn, zone: ZoneInfo, op: FilterOp) -> Any:
    name = quoted(column.column_name)
    kind = column.inferred_type
    if kind in _NUMERIC:
        return _finite_number(value, name)
    if kind == "date":
        return _date_value(value, name)
    if kind == "datetime":
        return _datetime_value(value, name, zone)
    if kind == "boolean":
        return _boolean_value(value, name)
    return _fold(_text_value(value, name), op)


def validate_filters(
    filters: Sequence[Filter], ctx: DatasetContext, *, time_zone: str | None = None
) -> list[ResolvedFilter]:
    """Check each filter against its column and coerce its values to the column type."""
    if len(filters) > MAX_FILTERS:
        raise ParameterError(f"Invalid parameters: at most {MAX_FILTERS} filters are allowed.")
    zone, _ = resolve_time_zone(time_zone)
    resolved: list[ResolvedFilter] = []
    for item in filters:
        column = ctx.column(item.column)
        name = quoted(column.column_name)
        kind = column.inferred_type
        if item.op in _RANGE_OPS and kind not in _ORDERED:
            raise ParameterError(
                f"Invalid parameters: column {name} is {kind}, so it cannot use {item.op}."
            )
        if item.op == "contains" and kind not in _TEXT:
            raise ParameterError(
                f"Invalid parameters: column {name} is {kind}; contains needs a text column."
            )
        if isinstance(item.value, list):
            value: Any = tuple(_coerce(v, column, zone, item.op) for v in item.value)
            if item.op == "between" and _first_instant(value[0]) > _first_instant(value[1]):
                raise ParameterError(
                    f"Invalid parameters: column {name} needs between [low, high] with low <= high."
                )
        else:
            value = _coerce(item.value, column, zone, item.op)
            if item.op == "contains" and not value:
                raise ParameterError(f"Invalid parameters: column {name} needs text to look for.")
        if kind in _TEXT and item.op in _SELECTING_OPS:
            _refuse_blank_label(column.column_name, value, ctx.frame)
        resolved.append(ResolvedFilter(column.column_name, item.op, kind, value))
    return resolved


def _refuse_blank_label(name: str, value: Any, frame: pd.DataFrame) -> None:
    """BlankLabelFilterError when a filter value is the blank group's label and no real value
    of the column is spelled that way (case and edge spaces ignored)."""
    labels = blank_labels(name)
    values = value if isinstance(value, tuple) else (value,)
    asked = {v.strip().casefold() for v in values if isinstance(v, str)} & labels
    if not asked:
        return
    real = (
        set(frame[name].dropna().astype(str).str.strip().str.casefold()) if name in frame else set()
    )
    if asked - real:
        raise BlankLabelFilterError(name)


def _comparable(series: pd.Series, kind: str, op: FilterOp) -> pd.Series:
    """The column in the form its coerced filter values compare with; missing stays missing."""
    if kind in _NUMERIC:
        numbers = pd.to_numeric(series, errors="coerce").astype(float)
        return numbers.where(np.isfinite(numbers))
    if kind in _DATES:
        return pd.to_datetime(series, errors="coerce")
    if kind == "boolean":
        return series.astype("boolean")
    text = series.astype("string")
    return text.str.casefold() if op == "contains" else text.str.strip().str.casefold()


_OPERATORS: dict[str, Callable[[pd.Series, Any], pd.Series]] = {
    "eq": lambda s, v: s == v,
    "neq": lambda s, v: s != v,
    "in": lambda s, v: s.isin(list(v)),
    "not_in": lambda s, v: ~s.isin(list(v)),
    "gt": lambda s, v: s > v,
    "gte": lambda s, v: s >= v,
    "lt": lambda s, v: s < v,
    "lte": lambda s, v: s <= v,
    "between": lambda s, v: (s >= v[0]) & (s <= v[1]),
    "contains": lambda s, v: s.str.contains(v, regex=False),  # both sides case-folded
}


def _day_mask(values: pd.Series, op: FilterOp, value: Any) -> pd.Series:
    """A datetime filter whose values may be whole days (CalendarDay): eq is that day, gt is
    after all of it, lte and between include up to its end, lt and gte start at its start."""
    if op in ("in", "not_in"):
        hits = pd.Series(False, index=values.index)
        for item in value:
            hits |= _day_mask(values, "eq", item)
        return hits if op == "in" else ~hits
    if op == "between":
        return _day_mask(values, "gte", value[0]) & _day_mask(values, "lte", value[1])
    if not isinstance(value, CalendarDay):
        return _OPERATORS[op](values, value)
    start, end = value.start, value.end
    within = (values >= start) & (values < end)
    by_op = {
        "eq": within,
        "neq": ~within,
        "gt": values >= end,
        "gte": values >= start,
        "lt": values < start,
        "lte": values < end,
    }
    return by_op[op]


def _op_mask(values: pd.Series, item: ResolvedFilter) -> pd.Series:
    if item.inferred_type == "datetime":
        return _day_mask(values, item.op, item.value)
    return _OPERATORS[item.op](values, item.value)


def filter_mask(frame: pd.DataFrame, filters: Sequence[ResolvedFilter]) -> pd.Series:
    """Rows matching every filter. A missing value never matches, whatever the operator."""
    mask = pd.Series(True, index=frame.index, dtype=bool)
    for item in filters:
        values = _comparable(frame[item.column], item.inferred_type, item.op)
        present = values.notna().to_numpy(dtype=bool)
        matched = _op_mask(values, item).astype("boolean").fillna(False).to_numpy(dtype=bool)
        mask &= present & matched
    return mask


def apply_filters(frame: pd.DataFrame, filters: Sequence[ResolvedFilter]) -> pd.DataFrame:
    return frame[filter_mask(frame, filters)]


# ----- time zone and date anchoring -----


def resolve_time_zone(name: str | None) -> tuple[ZoneInfo, list[ParamWarning]]:
    """The business time zone, or FALLBACK_TIME_ZONE with a warning if it is unknown."""
    if name:
        try:
            return ZoneInfo(name), []
        # OSError: a folder name such as "America" or an overlong name.
        except (ZoneInfoNotFoundError, ValueError, OSError):
            warning = ParamWarning(code="unknown_time_zone", time_zone=FALLBACK_TIME_ZONE)
            return ZoneInfo(FALLBACK_TIME_ZONE), [warning]
    return ZoneInfo(FALLBACK_TIME_ZONE), []


def date_column(ctx: DatasetContext, name: str | None = None) -> DatasetColumn:
    """The named date column, or the dataset's only date column (confirmed or auto-accepted)."""
    if name is not None:
        column = ctx.column(name)
        if column.inferred_type not in _DATES:
            raise ParameterError(
                f"Invalid parameters: column {quoted(name)} is {column.inferred_type}, not a date."
            )
        return column
    candidates = [
        c
        for c in ctx.columns
        if c.inferred_type in _DATES and effective_role(c) == "date" and c.column_name in ctx.frame
    ]
    if len(candidates) != 1:
        raise ParameterError(
            "Invalid parameters: confirm which column holds the dates (column roles)."
        )
    return candidates[0]


def calendar_dates(series: pd.Series) -> pd.Series:
    """Each value's calendar date as a midnight timestamp (times are business local time)."""
    return pd.to_datetime(series, errors="coerce").dt.normalize()


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _quarter_start(day: date) -> date:
    return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)


def is_month_end(day: date) -> bool:
    return (day + timedelta(days=1)).day == 1


def is_quarter_end(day: date) -> bool:
    following = day + timedelta(days=1)
    return following.day == 1 and following.month in (1, 4, 7, 10)


def last_month(anchor: date, *, finished_anchor: bool) -> tuple[date, date]:
    """The anchor's month when it is finished (its last day, anchor="data"), else the month
    before."""
    if finished_anchor and is_month_end(anchor):
        return _month_start(anchor), anchor
    end = _month_start(anchor) - timedelta(days=1)
    return _month_start(end), end


def last_quarter(anchor: date, *, finished_anchor: bool) -> tuple[date, date]:
    """The anchor's quarter when it is finished, else the quarter before."""
    if finished_anchor and is_quarter_end(anchor):
        return _quarter_start(anchor), anchor
    end = _quarter_start(anchor) - timedelta(days=1)
    return _quarter_start(end), end


def _period(
    preset: Preset,
    n: int | None,
    anchor: date,
    first: date,
    last: date,
    *,
    finished_anchor: bool = False,
) -> tuple[date, date]:
    """The calendar period of a preset.

    finished_anchor (owner decision 2026-12-16): with anchor="data" the anchor is the latest
    date in the data, so when it is the last day of its month that month is finished and
    last_month means it (and last_quarter the anchor's quarter on a quarter's last day).
    Otherwise, and always with anchor="today" (today is not finished), they mean the previous
    full month or quarter. No other preset changes.
    """
    if preset == "full":
        return first, last
    if preset in ("last_7_days", "last_30_days", "last_n_days"):
        days = {"last_7_days": 7, "last_30_days": 30}.get(preset, n or 1)
        return anchor - timedelta(days=days - 1), anchor
    if preset == "last_month":
        return last_month(anchor, finished_anchor=finished_anchor)
    if preset == "month_to_date":
        return _month_start(anchor), anchor
    if preset == "last_quarter":
        return last_quarter(anchor, finished_anchor=finished_anchor)
    return date(anchor.year, 1, 1), anchor  # year_to_date


def _period_unfinished(preset: Preset | None, anchor: date) -> bool:
    if preset == "month_to_date":
        return (anchor + timedelta(days=1)).month == anchor.month
    if preset == "year_to_date":
        return anchor != date(anchor.year, 12, 31)
    return False


def resolve_date_range(
    date_range: DateRange | None,
    ctx: DatasetContext,
    *,
    column: str | None = None,
    anchor: AnchorMode = "data",
    time_zone: str | None = None,
    now: datetime | date | None = None,
) -> ResolvedDateRange:
    """Inclusive calendar dates for the range, clipped to the data, with partial-period flags.

    No range means the full data. With anchor="data" relative presets count back from the
    latest date in the date column; with anchor="today" from today's date in the business
    time zone (now is for tests; it must be timezone-aware), or from now itself when it is a
    date (a CSV export re-runs a saved answer on the day it was asked). With anchor="data",
    last_month and last_quarter are the anchor's own month or quarter when the anchor is its
    last day (see _period).
    """
    zone, warnings = resolve_time_zone(time_zone)
    dates_column = date_column(ctx, column)
    name = dates_column.column_name
    dates = calendar_dates(ctx.frame[name]).dropna()
    if dates.empty:
        raise ParameterError(f"Invalid parameters: column {quoted(name)} has no dates.")
    first, last = dates.min().date(), dates.max().date()
    if isinstance(now, datetime) or now is None:
        today = (now or datetime.now(UTC)).astimezone(zone).date()
    else:
        today = now
    anchor_date = today if anchor == "today" else last
    date_range = date_range or DateRange(preset="full")
    preset = date_range.preset
    if preset is None:
        assert date_range.start is not None and date_range.end is not None  # noqa: S101 - model
        period_start, period_end = date_range.start, date_range.end
    else:
        period_start, period_end = _period(
            preset, date_range.n, anchor_date, first, last, finished_anchor=anchor == "data"
        )
    start, end = max(period_start, first), min(period_end, last)
    # Empty when no row falls in the period, also when it lies in a gap inside the data.
    empty = start > end or not bool(
        ((dates >= pd.Timestamp(start)) & (dates <= pd.Timestamp(end))).any()
    )
    if empty:
        start, end = period_start, period_end
        warnings.append(ParamWarning(code="empty_period", column=name, start=start, end=end))
    partial = not empty and (
        (start, end) != (period_start, period_end) or _period_unfinished(preset, anchor_date)
    )
    if partial:
        warnings.append(ParamWarning(code="partial_period", column=name, start=start, end=end))
    return ResolvedDateRange(
        column=name,
        anchor=anchor,
        anchor_date=anchor_date,
        preset=preset,
        period_start=period_start,
        period_end=period_end,
        start=start,
        end=end,
        data_start=first,
        data_end=last,
        partial=partial,
        empty=empty,
        time_zone=zone.key,
        warnings=warnings,
    )


def date_mask(frame: pd.DataFrame, resolved: ResolvedDateRange) -> pd.Series:
    """Rows whose calendar date lies in [start, end]; rows without a date never match."""
    days = calendar_dates(frame[resolved.column])
    inside = (days >= pd.Timestamp(resolved.start)) & (days <= pd.Timestamp(resolved.end))
    return pd.Series(inside.fillna(False).to_numpy(dtype=bool), index=frame.index)
