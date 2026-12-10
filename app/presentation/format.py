"""The only place numbers and dates become text (app/presentation/CLAUDE.md).

Babel with the business locale (en-CA, fr-CA, en-US, en-GB) and currency, so the output is the
same on every OS; Python's locale module and f-string number formatting are never used for
values users or the LLM see.

- Currency: 2 decimals (also for currencies Babel would show with 0 or 3).
- Counts: whole numbers with grouping. A non-whole value of a count metric (a mean, a per-day
  value) keeps up to 2 decimals instead of being rounded to a whole number.
- Percentages and % change: 1 decimal; changes carry a sign (+ or -, nothing for zero).
- Dates: the locale's medium format. None is a dash, never a number.

Values are rounded half-up here (Babel alone rounds half-even), from the decimal text of the
number, so 0.125 shows as 0.13 and 2.675 as 2.68. Any finite value formats exactly, however
large or small: decimal work runs with enough precision for the largest float (about 1.8e308)
and its decimals, since the default 28 digits would raise from about 1e26. parse_number reads
any of these strings back, with no-break, narrow no-break and ordinary spaces alike.

present() adds the display strings to a tool result after the tool has run; tools and the
answer key stay locale-free.
"""

from __future__ import annotations

import copy
import functools
import re
from collections.abc import Callable, Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any

from babel import Locale
from babel import dates as babel_dates
from babel import numbers as babel_numbers

from app.analytics.contract import ToolResult, Unit
from app.schemas.analysis import (
    BusinessLocale,
    DisplayTable,
    KpiDisplay,
    PresentedChartSpec,
    PresentedResult,
    ResultDisplay,
)

DASH = "—"
DEFAULT_LOCALE: BusinessLocale = "en-CA"  # the business_profiles defaults
DEFAULT_CURRENCY = "CAD"

_CENT = Decimal("0.01")
_TENTH = Decimal("0.1")
_ONE = Decimal("1")
_YES_NO = {"en": ("Yes", "No"), "fr": ("Oui", "Non")}
# Digits for every finite float written out with its decimals (the largest has 309 digits).
_PRECISION = 400


def _exact[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """Run with enough decimal precision that rounding (ours and Babel's) never raises."""

    @functools.wraps(function)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        with localcontext(prec=_PRECISION):
            return function(*args, **kwargs)

    return wrapper


def _babel_locale(locale: str) -> Locale:
    return Locale.parse(locale.replace("-", "_"))


def _decimal(value: float | int | Decimal) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    return Decimal(repr(value))  # the shortest text of the float, not its binary expansion


def _round(value: float | int | Decimal, step: Decimal) -> Decimal:
    rounded = _decimal(value).quantize(step, rounding=ROUND_HALF_UP)
    return abs(rounded) if rounded == 0 else rounded  # never "-0.00"


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float | Decimal) and not isinstance(value, bool)


def _pattern(locale: Locale, base: str, min_frac: int, max_frac: int) -> Any:
    pattern = copy.copy(babel_numbers.parse_pattern(base))
    pattern.frac_prec = (min_frac, max_frac)
    return pattern


def _signed(text: str, rounded: Decimal, locale: Locale, signed: bool) -> str:
    if signed and rounded > 0:
        return babel_numbers.get_plus_sign_symbol(locale) + text
    return text


@_exact
def format_currency(
    value: float | int | Decimal | None, locale: str, currency: str, *, signed: bool = False
) -> str:
    if value is None:
        return DASH
    loc = _babel_locale(locale)
    rounded = _round(value, _CENT)
    text = babel_numbers.format_currency(rounded, currency, locale=loc, currency_digits=False)
    return _signed(text, rounded, loc, signed)


@_exact
def format_number(
    value: float | int | Decimal | None,
    locale: str,
    *,
    decimals: int = 2,
    fixed: bool = False,
    signed: bool = False,
) -> str:
    """A plain number with grouping: up to `decimals` decimals (exactly that many if fixed)."""
    if value is None:
        return DASH
    loc = _babel_locale(locale)
    rounded = _round(value, Decimal(1).scaleb(-decimals))
    base = loc.decimal_formats[None].pattern
    pattern = _pattern(loc, base, decimals if fixed else 0, decimals)
    return _signed(pattern.apply(rounded, loc), rounded, loc, signed)


@_exact
def format_count(value: float | int | Decimal | None, locale: str, *, signed: bool = False) -> str:
    if value is None:
        return DASH
    if _decimal(value) != _decimal(value).to_integral_value():
        return format_number(value, locale, decimals=2, signed=signed)
    return format_number(value, locale, decimals=0, signed=signed)


@_exact
def format_percent(
    value: float | int | Decimal | None, locale: str, *, signed: bool = False
) -> str:
    """A value already in percent units (25.04 shows as 25.0%), with 1 decimal."""
    if value is None:
        return DASH
    loc = _babel_locale(locale)
    rounded = _round(value, _TENTH)
    pattern = _pattern(loc, loc.percent_formats[None].pattern, 1, 1)
    return _signed(pattern.apply(rounded / 100, loc), rounded, loc, signed)


def format_ratio(value: float | int | Decimal | None, locale: str) -> str:
    """A correlation coefficient or another ratio, with 2 decimals."""
    return format_number(value, locale, decimals=2, fixed=True)


def format_date(value: date | datetime | str | None, locale: str) -> str:
    """The locale's medium date (or date and time, for a value that has a time)."""
    if value is None:
        return DASH
    loc = _babel_locale(locale)
    if isinstance(value, str):
        text = value
        try:
            value = datetime.fromisoformat(text) if "T" in text else date.fromisoformat(text)
        except ValueError:
            return text[:200]
    if isinstance(value, datetime):
        # A naive value is shown as it is; an aware one in its own zone, never the server's.
        zone = value.tzinfo or babel_dates.UTC
        return babel_dates.format_datetime(value, "medium", tzinfo=zone, locale=loc)
    return babel_dates.format_date(value, "medium", locale=loc)


def format_period(start: date | str | None, end: date | str | None, locale: str) -> str:
    """A date range such as "Oct 1–31, 2026" (one date when start and end are the same)."""
    if start is None or end is None:
        return DASH
    first = date.fromisoformat(start) if isinstance(start, str) else start
    last = date.fromisoformat(end) if isinstance(end, str) else end
    return babel_dates.format_interval(first, last, "yMMMd", locale=_babel_locale(locale))


def format_bool(value: bool | None, locale: str) -> str:
    if value is None:
        return DASH
    yes, no = _YES_NO.get(_babel_locale(locale).language, _YES_NO["en"])
    return yes if value else no


# ----- reading formatted values back (grounding check) -----

_SPACES = re.compile(r"\s")  # includes U+00A0, U+202F and U+2009
_NUMBER = re.compile(r"[+-]?\d+(\.\d+)?")


def parse_number(text: str, locale: str) -> Decimal | None:
    """The number in a display string of this locale; None for a dash.

    Accepts currency, count, decimal and percent strings (a percent string gives the number
    shown: "25.0%" is 25.0) with no-break or ordinary spaces. Raises ValueError for text that
    is not one formatted number.
    """
    stripped = text.strip()
    if stripped in (DASH, "-", "–", ""):
        return None
    loc = _babel_locale(locale)
    group = babel_numbers.get_group_symbol(loc)
    decimal_symbol = babel_numbers.get_decimal_symbol(loc)
    cleaned = _SPACES.sub("", stripped).replace("−", "-")
    if not _SPACES.fullmatch(group):
        cleaned = cleaned.replace(group, "")
    kept = "".join(ch for ch in cleaned if ch.isdigit() or ch in "+-" or ch == decimal_symbol)
    kept = kept.replace(decimal_symbol, ".")
    if not _NUMBER.fullmatch(kept):
        raise ValueError("not a formatted number")
    try:
        return Decimal(kept)
    except InvalidOperation as exc:  # pragma: no cover - the pattern above admits only numbers
        raise ValueError("not a formatted number") from exc


# ----- adding display strings to a tool result -----

# Keys of tool data and how their values are shown. Metric keys follow the result's unit.
_METRIC_KEYS = frozenset(
    {"value", "value_a", "value_b", "mean", "min", "max", "q1", "q3", "iqr", "lower", "upper"}
)
_CHANGE_KEYS = frozenset({"change"})
_SIGNED_PERCENT_KEYS = frozenset({"pct_change"})
_PERCENT_KEYS = frozenset({"share_pct", "missing_pct", "duplicate_pct"})
_COUNT_KEYS = frozenset(
    {
        "rows",
        "groups",
        "n",
        "days",
        "rank",
        "missing",
        "distinct",
        "row_count",
        "column_count",
        "missing_cells",
        "duplicate_rows",
        "occurrences",
        "values_checked",
        "columns_with_missing",
    }
)
_DATE_KEYS = frozenset({"start", "end", "period_start", "min_period", "max_period"})
_RATIO_KEYS = frozenset({"coefficient"})
_TABLE_KEYS = ("rows", "flagged", "columns", "examples")
_POINT_CHARTS = frozenset({"line", "bar", "donut"})


class _Formatter:
    def __init__(self, result: ToolResult, locale: str, currency: str) -> None:
        self.locale = locale
        self.currency = currency
        self.unit: Unit | None = result.unit
        grouping = result.grouping or {}
        self.keys_are_periods = "grain" in grouping  # outlier_check per period

    def metric(self, value: Any, *, signed: bool = False) -> str:
        if self.unit == "currency":
            return format_currency(value, self.locale, self.currency, signed=signed)
        if self.unit == "count":
            return format_count(value, self.locale, signed=signed)
        if self.unit == "ratio":
            return format_number(value, self.locale, decimals=2, fixed=True, signed=signed)
        return format_number(value, self.locale, signed=signed)

    def leaf(self, key: str, value: Any) -> str:
        if value is None:
            return DASH
        if isinstance(value, bool):
            return format_bool(value, self.locale)
        if isinstance(value, list | tuple):
            return ", ".join(self.leaf("", v) for v in value)
        if key in _DATE_KEYS or (key == "key" and self.keys_are_periods):
            return format_date(str(value), self.locale)
        if not _is_number(value):
            return str(value)
        return self._number(key, value)

    def _number(self, key: str, value: Any) -> str:
        kinds: tuple[tuple[frozenset[str], Callable[[Any], str]], ...] = (
            (_METRIC_KEYS, self.metric),
            (_CHANGE_KEYS, lambda v: self.metric(v, signed=True)),
            (_SIGNED_PERCENT_KEYS, lambda v: format_percent(v, self.locale, signed=True)),
            (_PERCENT_KEYS, lambda v: format_percent(v, self.locale)),
            (_COUNT_KEYS, lambda v: format_count(v, self.locale)),
            (_RATIO_KEYS, lambda v: format_ratio(v, self.locale)),
        )
        for keys, render in kinds:
            if key in keys:
                return render(value)
        return format_number(value, self.locale)

    def values(self, data: Any, prefix: str = "") -> dict[str, str]:
        """Every scalar (or list of scalars) of data, by dotted path; rows are in table."""
        out: dict[str, str] = {}
        if not isinstance(data, Mapping):
            return out
        for key, value in data.items():
            path = f"{prefix}{key}"
            if isinstance(value, Mapping):
                out.update(self.values(value, f"{path}."))
            elif isinstance(value, list) and any(isinstance(v, Mapping | list) for v in value):
                continue
            else:
                out[path] = self.leaf(str(key), value)
        return out

    def table(self, data: Any) -> DisplayTable | None:
        if not isinstance(data, Mapping):
            return None
        for name in _TABLE_KEYS:
            rows = data.get(name)
            if isinstance(rows, list) and all(isinstance(r, Mapping) for r in rows):
                columns = list(dict.fromkeys(k for r in rows for k in r))
                cells = [[self.leaf(c, r.get(c)) for c in columns] for r in rows]
                return DisplayTable(columns=columns, rows=cells)
        return None

    def kpi(self, result: ToolResult, values: dict[str, str]) -> KpiDisplay | None:
        if result.chart_spec.type != "kpi":
            return None
        data = result.data if isinstance(result.data, Mapping) else {}
        value = values.get("value") or values.get("period_a.value")
        value = value or values.get("duplicate_rows")
        if value is None:
            return None
        period = base = None
        if isinstance(data.get("period_a"), Mapping) and isinstance(data.get("period_b"), Mapping):
            a, b = data["period_a"], data["period_b"]
            period = format_period(a.get("start"), a.get("end"), self.locale)
            base = format_period(b.get("start"), b.get("end"), self.locale)
        return KpiDisplay(
            value=value,
            change=values.get("change"),
            pct_change=values.get("pct_change"),
            percent=values.get("duplicate_pct"),
            period=period,
            base_period=base,
        )

    def point_labels(self, result: ToolResult) -> list[str]:
        chart = result.chart_spec
        data = result.data
        if chart.type not in _POINT_CHARTS or chart.y is None or not isinstance(data, Mapping):
            return []
        rows = data.get("rows") if isinstance(data.get("rows"), list) else data.get("values")
        if not isinstance(rows, list):
            return []
        return [self.leaf(chart.y, r.get(chart.y)) for r in rows if isinstance(r, Mapping)]


def present(result: ToolResult, locale: BusinessLocale, currency: str) -> PresentedResult:
    """The result with display strings for the business locale and currency."""
    fmt = _Formatter(result, locale, currency)
    values = fmt.values(result.data)
    date_range = None
    if result.date_range is not None:
        date_range = format_period(result.date_range.start, result.date_range.end, locale)
    display = ResultDisplay(
        locale=locale,
        currency=currency,
        values=values,
        table=fmt.table(result.data),
        kpi=fmt.kpi(result, values),
        point_labels=fmt.point_labels(result),
        date_range=date_range,
    )
    chart = PresentedChartSpec(
        **result.chart_spec.model_dump(), locale=locale, currency=currency, unit=result.unit
    )
    fields = {name: getattr(result, name) for name in ToolResult.model_fields}
    return PresentedResult(**{**fields, "chart_spec": chart, "display": display})
