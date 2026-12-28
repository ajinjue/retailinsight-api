"""The only place numbers and dates become text (app/presentation/CLAUDE.md).

Babel with the business locale (en-CA, fr-CA, en-US, en-GB) and currency, so the output is the
same on every OS; Python's locale module and f-string number formatting are never used for
values users or the LLM see.

- Currency: 2 decimals (also for currencies Babel would show with 0 or 3). A symbol written
  before the number that ends in a letter or a period gets a no-break space before the digits
  (FCFA, NBSP, 185,445.03; also CHF and "Cg."): glued, the grounding check would read it
  as letters glued to a number. "$", "CA$", "US$", the euro sign and fr-CA (number first)
  are unchanged.
- Counts: whole numbers with grouping. A non-whole value of a count metric (a mean, a per-day
  value) keeps up to 2 decimals instead of being rounded to a whole number.
- Percentages and % change: 1 decimal; changes carry a sign (+ or -, nothing for zero).
- Dates: the locale's medium format, also for a date metric (min, max or mean of a date
  column) and for group keys of a date dimension (present() is given the column types).
  None is a dash, never a number.

Values are rounded half-up here (Babel alone rounds half-even), from the decimal text of the
number, so 0.125 shows as 0.13 and 2.675 as 2.68. Any finite value formats exactly, however
large or small: decimal work runs with enough precision for the largest float (about 1.8e308)
and its decimals, since the default 28 digits would raise from about 1e26. parse_number reads
any of these strings back, with no-break, narrow no-break and ordinary spaces alike.

- Groups of a column Enrich derived from the date (grouping.calendar): stored values stay
  the same for every locale; days of the week and months are named by Babel ("Saturday",
  "samedi"), quarters "Q1"/"T1", seasons and true/false groups get readable labels
  ("Weekend"/"Weekdays", "Fin de semaine"/"Jours de semaine"), holiday names the holidays
  package's French name when it has one, and the empty holiday group "(no holiday)".

present() adds the display strings to a tool result after the tool has run; tools and the
answer key stay locale-free.
"""

from __future__ import annotations

import copy
import functools
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

from babel import Locale
from babel import dates as babel_dates
from babel import numbers as babel_numbers

from app.analytics.charts import MIN_CHART_ROWS
from app.analytics.contract import ToolResult, Unit
from app.presentation.derived import derived_notes
from app.presentation.undated import blank_label, undated_note, undated_warning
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

_NBSP = "\u00a0"  # no-break space
_CENT = Decimal("0.01")
_TENTH = Decimal("0.1")
_ONE = Decimal("1")
_YES_NO = {"en": ("Yes", "No"), "fr": ("Oui", "Non")}
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_SEASONS = {
    "en": {"winter": "winter", "spring": "spring", "summer": "summer", "autumn": "autumn"},
    "fr": {"winter": "hiver", "spring": "printemps", "summer": "été", "autumn": "automne"},
}
# true/false groups of a calendar column: (label for true, label for false)
_FLAG_LABELS = {
    "en": {
        "is_weekend": ("Weekend", "Weekdays"),
        "is_public_holiday": ("Public holidays", "Other days"),
        "is_holiday_week": ("Holiday weeks", "Other weeks"),
    },
    "fr": {
        "is_weekend": ("Fin de semaine", "Jours de semaine"),
        "is_public_holiday": ("Jours fériés", "Autres jours"),
        "is_holiday_week": ("Semaines avec un jour férié", "Autres semaines"),
    },
}
NO_HOLIDAY = {"en": "(no holiday)", "fr": "(aucun jour férié)"}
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
    return _signed(_spaced_symbol(text, currency, loc), rounded, loc, signed)


def _spaced_symbol(text: str, currency: str, locale: Locale) -> str:
    """A no-break space between a symbol ending in a letter or "." and the digits after it."""
    symbol = babel_numbers.get_currency_symbol(currency, locale=locale)
    if not symbol or not (symbol[-1].isalpha() or symbol[-1] == "."):
        return text
    at = text.find(symbol)
    end = at + len(symbol)
    if at == -1 or end >= len(text) or not text[end].isdigit():
        return text  # the symbol follows the number (fr-CA) or is already spaced
    return text[:end] + _NBSP + text[end:]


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


_POINTS = {"en": "{n} percentage points", "fr": "{n} points de pourcentage"}
_POINT = {"en": "{n} percentage point", "fr": "{n} point de pourcentage"}


def format_points(value: float | int | Decimal | None, locale: str, *, signed: bool = False) -> str:
    """A change of a percentage, in percentage points with 1 decimal (+1.2 percentage points),
    rounded once from the unrounded value."""
    if value is None:
        return DASH
    number = format_number(value, locale, decimals=1, fixed=True, signed=signed)
    one = abs(_round(value, _TENTH)) == 1
    return (_POINT if one else _POINTS)[_language(locale)].format(n=number)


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


def _language(locale: str) -> str:
    return "fr" if locale.startswith("fr") else "en"


@functools.lru_cache(maxsize=64)
def _french_holiday_names(
    country: str, region: str | None, years: tuple[int, ...]
) -> dict[str, str]:
    """English holiday name -> the holidays package's French name for the same day (empty
    when the package has no French names for this country)."""
    import holidays  # only for French holiday labels

    english = holidays.country_holidays(country, subdiv=region, years=years)
    if "fr" not in (getattr(english, "supported_languages", ()) or ()):
        return {}
    french = holidays.country_holidays(country, subdiv=region, years=years, language="fr")
    return {str(name): str(french[day]) for day, name in english.items() if day in french}


def _holiday_label(text: str, locale: str, place: Mapping[str, Any] | None) -> str:
    if _language(locale) != "fr" or not place:
        return text
    country, region = place.get("country"), place.get("region")
    years = tuple(y for y in place.get("years") or () if isinstance(y, int) and 1901 <= y <= 2099)[
        :30
    ]
    if not isinstance(country, str) or not years:
        return text
    names = _french_holiday_names(country, region if isinstance(region, str) else None, years)
    return names.get(text, text)


def _named(output: str, text: str, locale: str) -> str | None:
    """Babel's name of a day of the week, month or quarter (None: not one of them)."""
    babel = _babel_locale(locale)
    if output == "day_of_week" and text in _WEEKDAYS:
        return str(babel.days["format"]["wide"][_WEEKDAYS.index(text)])
    if output == "month" and text in _MONTHS:
        return str(babel.months["stand-alone"]["wide"][_MONTHS.index(text) + 1])
    if output == "quarter" and text[1:] in ("1", "2", "3", "4"):
        return str(babel.quarters["format"]["abbreviated"][int(text[1:])])
    return None


def calendar_label(
    output: str, value: Any, locale: str, place: Mapping[str, Any] | None = None
) -> str:
    """The display label of a group key of a date-derived column (see the module notes)."""
    language = _language(locale)
    if value is None:
        return NO_HOLIDAY[language] if output == "holiday_name" else DASH
    if output in _FLAG_LABELS[language] and isinstance(value, bool):
        yes, no = _FLAG_LABELS[language][output]
        return yes if value else no
    text = str(value)
    if output == "season":
        return _SEASONS[language].get(text, text)
    if output == "holiday_name":
        return _holiday_label(text, locale, place)
    return _named(output, text, locale) or text


_BAND_NAMES = {
    "en": {"Low": "Low", "Medium": "Medium", "High": "High"},
    "fr": {"Low": "Faible", "Medium": "Moyen", "High": "Élevé"},
}
_BAND_RANGES = {
    "en": {
        "Low": "{name} (up to {a})",
        "Medium": "{name} (above {a} up to {b})",
        "High": "{name} (above {b})",
    },
    "fr": {
        "Low": "{name} (jusqu'à {a})",
        "Medium": "{name} (plus de {a} jusqu'à {b})",
        "High": "{name} (plus de {b})",
    },
}


def format_limit(value: float, locale: str, currency: str | None) -> str:
    """A value band limit: in the currency for a money column, else as a plain number."""
    if currency is not None:
        return format_currency(value, locale, currency)
    return format_count(value, locale)


def band_label(band: Any, limits: Sequence[float], locale: str, currency: str | None = None) -> str:
    """A value band with its limits (owner decision 2026-12-23): Low is up to and including
    the first limit, Medium above it up to and including the second, High above the second."""
    language = _language(locale)
    if band is None:
        return DASH
    text = str(band)
    if text not in _BAND_NAMES[language] or len(limits) != 2:
        return text
    a, b = (format_limit(float(v), locale, currency) for v in limits)
    return _BAND_RANGES[language][text].format(name=_BAND_NAMES[language][text], a=a, b=b)


def format_period_label(value: date | str, grain: str, locale: str) -> str | None:
    """A whole month, quarter or year by its name, from its first day: "December 2025"
    ("décembre 2025"), "Q4 2025" ("T4 2025"), "2025"; None for days and weeks."""
    day = date.fromisoformat(value[:10]) if isinstance(value, str) else value
    babel = _babel_locale(locale)
    if grain == "month":
        return str(babel_dates.format_date(day, "LLLL y", locale=babel))
    if grain == "quarter":
        quarter = (day.month - 1) // 3 + 1
        return f"{babel.quarters['format']['abbreviated'][quarter]} {day.year}"
    if grain == "year":
        return format_year(day.year)
    return None


def format_year(value: int) -> str:
    """A calendar year, as every locale writes it: 2026 (never grouped as 2,026)."""
    return str(int(value))


def format_bool(value: bool | None, locale: str) -> str:
    if value is None:
        return DASH
    yes, no = _YES_NO.get(_babel_locale(locale).language, _YES_NO["en"])
    return yes if value else no


# ----- reading formatted values back (grounding check) -----

_SPACES = re.compile(r"\s")  # includes U+00A0, U+202F and U+2009
_AFFIX_MARKS = frozenset("+-%")


@functools.cache
def _currency_marks(locale: str) -> frozenset[str]:
    """Every currency symbol of this locale (as Babel writes them, without spaces) and code."""
    loc = _babel_locale(locale)
    marks: set[str] = set()
    for code in babel_numbers.list_currencies():
        marks.add(code)
        marks.add(_SPACES.sub("", babel_numbers.get_currency_symbol(code, locale=loc)))
    return frozenset(marks)


def _affix_ok(text: str, locale: str) -> bool:
    """Text around the number: spaces, a sign, % and at most one currency symbol or code of the
    locale ("CA$", "$ US", "FCFA", "CHF"). Any other text ("Q3 2024", "12 apples") is refused."""
    rest = "".join(ch for ch in text if not (ch.isspace() or ch in _AFFIX_MARKS))
    return not rest or rest in _currency_marks(locale)


def _grouped_digits(core: str, group: str, decimal_symbol: str) -> str | None:
    """The digits of a number written with this locale's grouping (or none), as "1234.5"."""
    whole, _, fraction = core.partition(decimal_symbol)
    if decimal_symbol in fraction or (decimal_symbol in core and not fraction.isdigit()):
        return None
    grouped = re.fullmatch(rf"\d{{1,3}}(?:{re.escape(group)}\d{{3}})*", whole)
    if not (grouped or whole.isdigit()):
        return None
    digits = whole.replace(group, "")
    return f"{digits}.{fraction}" if fraction else digits


def parse_number(text: str, locale: str) -> Decimal | None:
    """The number in a display string of this locale; None for a dash.

    Accepts currency, count, decimal and percent strings (a percent string gives the number
    shown: "25.0%" is 25.0) with no-break or ordinary spaces. Raises ValueError for text that
    is not one formatted number, such as "Q3 2024" or "1.2.3".
    """
    stripped = text.strip()
    if stripped in (DASH, "-", "–", ""):
        return None
    loc = _babel_locale(locale)
    group = babel_numbers.get_group_symbol(loc)
    decimal_symbol = babel_numbers.get_decimal_symbol(loc)
    spaced = bool(_SPACES.fullmatch(group))  # fr-CA groups with a (no-break) space
    cleaned = stripped.replace("−", "-")
    inner = r"\s" if spaced else re.escape(group)
    found = re.search(rf"\d(?:[\d{inner}{re.escape(decimal_symbol)}]*\d)?", cleaned)
    if found is None:
        raise ValueError("not a formatted number")
    prefix, suffix = cleaned[: found.start()], cleaned[found.end() :]
    core = _SPACES.sub(" ", found.group()) if spaced else found.group()
    digits = _grouped_digits(core, " " if spaced else group, decimal_symbol)
    signs = [ch for ch in prefix + suffix if ch in "+-"]
    if (
        digits is None
        or len(signs) > 1
        or not (_affix_ok(prefix, locale) and _affix_ok(suffix, locale))
    ):
        raise ValueError("not a formatted number")
    return Decimal(f"-{digits}" if signs == ["-"] else digits)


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
        "periods_asked",
        "periods_checked",
        "rows_used",
        "columns_with_missing",
        "with_sales",
        "without_sales",
        "flagged_days",
        "holidays_without_sales",
        "derived_column_count",
        "derived_left_out",
    }
)
_DATE_KEYS = frozenset({"start", "end", "period_start", "min_period", "max_period"})
_RATIO_KEYS = frozenset({"coefficient"})
_TABLE_KEYS = ("rows", "flagged", "columns", "examples")
# outlier_check's table lists only the flagged values; the others are drawn from the chart.
# A single value is shown as a table chart (charts.py), so its table lists that value:
# otherwise an unflagged value would appear nowhere (owner, 2026-12-28).
_ALL_VALUES_TABLE_KEYS = ("values", *_TABLE_KEYS)
_POINT_CHARTS = frozenset({"line", "bar", "donut"})


_DATE_TYPES = frozenset({"date", "datetime"})
_COUNT_AGGS = frozenset({"count", "count_distinct"})


class _Formatter:
    def __init__(
        self,
        result: ToolResult,
        locale: str,
        currency: str,
        column_types: Mapping[str, str],
    ) -> None:
        self.locale = locale
        self.currency = currency
        self.unit: Unit | None = result.unit
        grouping = result.grouping or {}
        metric = result.metric
        # Min, max or mean of a date column is a date (counts of it are numbers).
        self.metric_is_date = (
            metric is not None
            and metric.agg not in _COUNT_AGGS
            and column_types.get(metric.column) in _DATE_TYPES
        )
        dimension = grouping.get("dimension")
        self.keys_are_dates = "grain" in grouping or (  # periods, or a date dimension
            isinstance(dimension, str) and column_types.get(dimension) in _DATE_TYPES
        )
        data = result.data if isinstance(result.data, Mapping) else {}
        self.change_in_days = data.get("change_unit") == "days"
        self.change_in_points = data.get("change_unit") == "points"
        calendar = grouping.get("calendar")
        self.calendar = calendar if isinstance(calendar, str) else None
        bands = grouping.get("bands")
        self.band_limits: list[float] | None = None
        self.band_currency: str | None = None
        if isinstance(bands, Mapping) and isinstance(bands.get("limits"), list):
            self.band_limits = [float(v) for v in bands["limits"]]
            self.band_currency = currency if bands.get("money") else None
        place = grouping.get("holiday_place")
        self.holiday_place = place if isinstance(place, Mapping) else None

    def metric(self, value: Any, *, signed: bool = False) -> str:
        if self.unit == "currency":
            return format_currency(value, self.locale, self.currency, signed=signed)
        if self.unit == "count":
            return format_count(value, self.locale, signed=signed)
        if self.unit == "ratio":
            return format_number(value, self.locale, decimals=2, fixed=True, signed=signed)
        if self.unit == "percent":
            return format_percent(value, self.locale, signed=signed)
        return format_number(value, self.locale, signed=signed)

    def _is_date(self, key: str, value: Any) -> bool:
        if key in _DATE_KEYS or (key == "key" and self.keys_are_dates):
            return True
        return self.metric_is_date and key in _METRIC_KEYS and isinstance(value, str)

    def cell(self, key: str, value: Any) -> str:
        """A table cell: a calendar group's key gets its label, anything else as leaf."""
        label = self.group_label(key, value)
        return label if label is not None else self.leaf(key, value)

    def group_label(self, key: str, value: Any) -> str | None:
        """The label of a calendar group or a value band ("Public holidays", "Low (up to
        $51.49)"); None for any other cell."""
        if key != "key":
            return None
        if self.calendar is not None:
            return calendar_label(self.calendar, value, self.locale, self.holiday_place)
        if self.band_limits is not None and value is not None:
            return band_label(value, self.band_limits, self.locale, self.band_currency)
        return None

    def leaf(self, key: str, value: Any) -> str:
        if value is None:
            return DASH
        if isinstance(value, bool):
            return format_bool(value, self.locale)
        if isinstance(value, list | tuple):
            return ", ".join(self.leaf("", v) for v in value)
        if self._is_date(key, value):
            return format_date(str(value), self.locale)
        if not _is_number(value):
            return str(value)
        return self._number(key, value)

    def _number(self, key: str, value: Any) -> str:
        if self.change_in_days and key in _CHANGE_KEYS:
            return format_count(value, self.locale, signed=True)
        if self.change_in_points and key in _CHANGE_KEYS:
            return format_points(value, self.locale, signed=True)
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

    def table(
        self, result: ToolResult, cell: Callable[[str, Any], str] | None = None
    ) -> DisplayTable | None:
        data = result.data
        if not isinstance(data, Mapping):
            return None
        render = cell or self.cell
        for name in _table_keys(result):
            rows = data.get(name)
            if isinstance(rows, list) and all(isinstance(r, Mapping) for r in rows):
                columns = list(dict.fromkeys(k for r in rows for k in r))
                cells = [[render(c, r.get(c)) for c in columns] for r in rows]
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


def _table_keys(result: ToolResult) -> tuple[str, ...]:
    """The data lists a result's table can come from, the first present one wins."""
    data = result.data if isinstance(result.data, Mapping) else {}
    values = data.get("values")
    if (
        result.tool_name == "outlier_check"
        and isinstance(values, list)
        and len(values) < MIN_CHART_ROWS
    ):
        return _ALL_VALUES_TABLE_KEYS
    return _TABLE_KEYS


def hidden_values(tool_name: str, data: Any) -> frozenset[str]:
    """Display values never shown to the LLM or in a templated answer (the result keeps
    them, for "How this was calculated"): outlier_check's lower limit when it is below zero
    and no checked value is negative, since no value can fall below it (owner, 2026-12-16)."""
    if tool_name != "outlier_check" or not isinstance(data, Mapping):
        return frozenset()
    limits = data.get("bounds")
    lower: Any = limits.get("lower") if isinstance(limits, Mapping) else None
    if not _is_number(lower) or lower >= 0:
        return frozenset()
    rows = [*(data.get("values") or []), *(data.get("flagged") or [])]
    checked: list[Any] = [r.get("value") for r in rows if isinstance(r, Mapping)]
    if any(_is_number(v) and v < 0 for v in checked):
        return frozenset()
    return frozenset({"bounds.lower"})


def _group_rows(data: Any) -> list[Mapping[str, Any]]:
    rows = data.get("rows") if isinstance(data, Mapping) else None
    return [r for r in rows if isinstance(r, Mapping)] if isinstance(rows, list) else []


def _blank_label(result: ToolResult, locale: str) -> str | None:
    """The blank group's label when a result grouped by a dimension has a group with no
    value (group_by_dimension keeps it; its key is null in data)."""
    dimension = (result.grouping or {}).get("dimension")
    if not isinstance(dimension, str) or not dimension:
        return None
    rows = _group_rows(result.data)
    if not any("key" in r and r["key"] is None for r in rows):
        return None
    if (result.grouping or {}).get("calendar") == "holiday_name":
        return NO_HOLIDAY[_language(locale)]
    return blank_label(dimension, locale)


def _with_blank_label(
    table: DisplayTable | None, data: Any, label: str | None
) -> DisplayTable | None:
    """The display table with the blank group's key cell showing its label, not a dash."""
    if table is None or label is None or "key" not in table.columns:
        return table
    index = table.columns.index("key")
    rows = _group_rows(data)
    cells = [
        [
            label if i == index and n < len(rows) and rows[n].get("key") is None else cell
            for i, cell in enumerate(row)
        ]
        for n, row in enumerate(table.rows)
    ]
    return DisplayTable(columns=table.columns, rows=cells)


def present(
    result: ToolResult,
    locale: BusinessLocale,
    currency: str,
    column_types: Mapping[str, str] | None = None,
    derivations: Mapping[str, Mapping[str, Any]] | None = None,
) -> PresentedResult:
    """The result with display strings for the business locale and currency.

    column_types (column name to inferred type) lets date metrics and date group keys show
    as dates; without it they show as their ISO text. derivations (derived column name to its
    derivation) gives the "How this was calculated" notes of the derived columns used.
    """

    fmt = _Formatter(result, locale, currency, column_types or {})
    values = fmt.values(result.data)
    date_range = None
    if result.date_range is not None:
        date_range = format_period(result.date_range.start, result.date_range.end, locale)
    label = _blank_label(result, locale)
    undated = undated_warning(result.warnings)
    display = ResultDisplay(
        locale=locale,
        currency=currency,
        values=values,
        table=_with_blank_label(fmt.table(result), result.data, label),
        kpi=fmt.kpi(result, values),
        point_labels=fmt.point_labels(result),
        date_range=date_range,
        blank_label=label,
        undated_note=(
            undated_note(undated, locale, format_count(undated.count, locale))
            if undated is not None
            else None
        ),
        derived_notes=derived_notes(result, derivations or {}, locale, format_count),
    )
    chart = PresentedChartSpec(
        **result.chart_spec.model_dump(), locale=locale, currency=currency, unit=result.unit
    )
    fields = {name: getattr(result, name) for name in ToolResult.model_fields}
    return PresentedResult(**{**fields, "chart_spec": chart, "display": display})


# ----- raw values for machine-readable exports (CSV) -----
# The same key rules as the display strings above, without the locale: a dot decimal, no
# grouping, no currency sign. Rounding is the display's (cents for currency, one decimal for
# percentages, whole counts), so a CSV value matches the number on screen. Percentages are
# numbers in percent units (25.04% is 25.0, its heading says "(%)"). Dates stay ISO text.


def _raw_kind(fmt: _Formatter, key: str) -> str:
    """The number kind of a data key, as _Formatter._number decides it."""
    if fmt.change_in_days and key in _CHANGE_KEYS:
        return "count"
    if key in _METRIC_KEYS or key in _CHANGE_KEYS:
        return fmt.unit if fmt.unit in ("currency", "count", "ratio", "percent") else "number"
    if key in _SIGNED_PERCENT_KEYS or key in _PERCENT_KEYS:
        return "percent"
    if key in _COUNT_KEYS:
        return "count"
    if key in _RATIO_KEYS:
        return "ratio"
    return "number"


def _plain(value: Decimal, *, trim: bool) -> str:
    text = f"{value:f}"
    if trim and "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def raw_number(value: float | int | Decimal, kind: str) -> str:
    """A number as plain text: currency with 2 decimals, a percentage with 1, a count whole
    (2 decimals when it is not), a ratio with 2, anything else with up to 2."""
    if kind == "currency":
        return _plain(_round(value, _CENT), trim=False)
    if kind == "percent":
        return _plain(_round(value, _TENTH), trim=False)
    if kind == "ratio":
        return _plain(_round(value, _CENT), trim=False)
    if kind == "count" and _decimal(value) == _decimal(value).to_integral_value():
        return _plain(_round(value, Decimal(1)), trim=False)
    return _plain(_round(value, _CENT), trim=True)


def _raw_leaf(fmt: _Formatter, key: str, value: Any) -> str:
    # A calendar group's or a band's label is text, as on screen ("Public holidays", not
    # "true"; "Low (up to $51.49)", not "Low").
    label = fmt.group_label(key, value)
    if label is not None:
        return label
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list | tuple):
        return ", ".join(_raw_leaf(fmt, "", v) for v in value)
    if not _is_number(value):
        return str(value)  # text labels, and dates as their ISO text
    return raw_number(value, _raw_kind(fmt, key))


@dataclass(frozen=True)
class RawDisplay:
    """A result's table and chart point values as raw text, and each numeric key's unit
    ("CAD", "%", "days"; none for counts and plain numbers)."""

    table: DisplayTable | None
    point_labels: list[str]
    units: dict[str, str]


def _raw_labels(fmt: _Formatter, result: PresentedResult, data: Mapping[str, Any]) -> list[str]:
    """point_labels as raw text: the chart's y value of each row."""
    y = result.chart_spec.y
    if result.chart_spec.type not in _POINT_CHARTS or y is None:
        return []
    rows = data.get("rows") if isinstance(data.get("rows"), list) else data.get("values")
    if not isinstance(rows, list):
        return []
    return [_raw_leaf(fmt, y, r.get(y)) for r in rows if isinstance(r, Mapping)]


def _raw_units(fmt: _Formatter, currency: str, data: Mapping[str, Any]) -> dict[str, str]:
    """The unit of every key that holds a number in the result's row lists."""
    numeric: set[str] = set()
    for name in (*_TABLE_KEYS, "values"):
        items = data.get(name)
        rows = [r for r in items if isinstance(r, Mapping)] if isinstance(items, list) else []
        for row in rows:
            numeric.update(k for k, v in row.items() if _is_number(v))
    units: dict[str, str] = {}
    for key in sorted(numeric):
        kind = _raw_kind(fmt, key)
        if fmt.change_in_days and key in _CHANGE_KEYS:
            units[key] = "days"
        elif kind == "currency":
            units[key] = currency
        elif kind == "percent":
            units[key] = "%"
    return units


@dataclass(frozen=True)
class RawKpiCell:
    """One value of a KPI answer as raw text: its data key ("value", "period_a",
    "period_a.value", "change", ...), the text, and its unit ("CAD", "%", "days", "points";
    none for counts and plain numbers)."""

    key: str
    text: str
    unit: str | None = None


_KPI_KEYS = ("value", "duplicate_rows", "duplicate_pct")
_KPI_PERIODS = ("period_a", "period_b")


def _raw_period(period: Mapping[str, Any]) -> str:
    start, end = period.get("start"), period.get("end")
    if not isinstance(start, str) or not isinstance(end, str):
        return ""
    return start if start == end else f"{start} to {end}"


def raw_kpi(result: PresentedResult) -> list[RawKpiCell]:
    """A single-number answer (a KPI card) as raw cells, in the card's order: the value, or
    for a comparison each period and its value, then the change and the % change; empty for
    any other result. Rounding and units are the CSV table's (raw_display)."""
    if result.chart_spec.type != "kpi" or not isinstance(result.data, Mapping):
        return []
    fmt = _Formatter(result, result.display.locale, result.display.currency, {})
    data = result.data

    def cell(key: str, leaf: str, value: Any) -> RawKpiCell:
        kind = _raw_kind(fmt, leaf)
        text = _raw_leaf(fmt, leaf, value)
        unit = None
        if fmt.change_in_days and leaf in _CHANGE_KEYS:
            unit = "days"
        elif fmt.change_in_points and leaf in _CHANGE_KEYS:
            unit = "points"
        elif _is_number(value) and kind == "currency":
            unit = result.display.currency
        elif _is_number(value) and kind == "percent":
            unit = "%"
        return RawKpiCell(key=key, text=text, unit=unit)

    cells: list[RawKpiCell] = []
    periods = [data.get(p) for p in _KPI_PERIODS]
    if all(isinstance(p, Mapping) for p in periods):
        for name, period in zip(_KPI_PERIODS, periods, strict=True):
            assert isinstance(period, Mapping)  # noqa: S101 - checked above
            cells.append(RawKpiCell(key=name, text=_raw_period(period)))
            cells.append(cell(f"{name}.value", "value", period.get("value")))
        cells.append(cell("change", "change", data.get("change")))
        if not fmt.change_in_points:  # a change of a percentage has no % change
            cells.append(cell("pct_change", "pct_change", data.get("pct_change")))
        return cells
    return [cell(key, key, data[key]) for key in _KPI_KEYS if key in data]


def raw_display(result: PresentedResult) -> RawDisplay:
    fmt = _Formatter(result, result.display.locale, result.display.currency, {})
    data = result.data if isinstance(result.data, Mapping) else {}
    return RawDisplay(
        table=_with_blank_label(
            fmt.table(result, cell=lambda key, value: _raw_leaf(fmt, key, value)),
            result.data,
            result.display.blank_label,
        ),
        point_labels=_raw_labels(fmt, result, data),
        units=_raw_units(fmt, result.display.currency, data),
    )
