"""Grouping by a date-derived column (added by Enrich, PRD 10.8; owner decisions 2026-12-22).

- Rows without a date have no day of the week, month or holiday flag: they are left out (and
  counted by the usual undated_rows warning), never grouped as a blank group or as False.
- Weekdays, weekends and holidays are always compared per day, and so are other groups that
  cover different numbers of days (months of a dataset that spans 18 months): a sum or count
  becomes the average per day with recorded sales (days with at least one row in the group).
  grouping.normalise_reason says why: "pooled_years" when a time-of-year group (month,
  quarter, season) holds days of more than one year, "unequal_days" otherwise. Year and
  week are real periods and keep totals.
- day_of_week, month, quarter and season come out in calendar order (Monday to Sunday,
  January to December) with a rank column (1 = highest, or lowest when sorted ascending).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import pandas as pd

from app.analytics.params import DatasetContext, calendar_dates, date_column
from app.schemas.datasets import DatasetColumn

NormaliseReason = Literal["pooled_years", "unequal_days"]
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = (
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
ORDER: dict[str, tuple[str, ...]] = {
    "day_of_week": WEEKDAYS,
    "month": MONTHS,
    "quarter": ("Q1", "Q2", "Q3", "Q4"),
    "season": ("winter", "spring", "summer", "autumn"),
}
TIME_OF_YEAR = frozenset({"month", "quarter", "season"})
HOLIDAY_OUTPUTS = frozenset({"is_public_holiday", "holiday_name", "is_holiday_week"})
ALWAYS_PER_DAY = HOLIDAY_OUTPUTS | {"day_of_week", "is_weekend"}
PERIODS = frozenset({"year", "week"})  # real periods: totals stay totals
DATE_OPERATIONS = frozenset({"add_date_parts", "add_calendar_features"})


@dataclass(frozen=True)
class CalendarDimension:
    output: str  # the step's name for the column ("day_of_week"), whatever it is stored as
    source: str  # the date column it was read from
    country: str | None = None  # calendar features: the place the holidays are for
    region: str | None = None

    @property
    def ordered(self) -> bool:
        return self.output in ORDER

    @property
    def per_day(self) -> bool:
        """Whether groups of this column are compared per day."""
        return self.output not in PERIODS


def calendar_dimension(column: DatasetColumn) -> CalendarDimension | None:
    derivation = column.derivation if column.is_derived else None
    if not derivation or derivation.get("operation") not in DATE_OPERATIONS:
        return None
    output, source = derivation.get("output"), derivation.get("source")
    if not isinstance(output, str) or not isinstance(source, str):
        return None
    country, region = derivation.get("country"), derivation.get("region")
    return CalendarDimension(
        output,
        source,
        country if isinstance(country, str) else None,
        region if isinstance(region, str) else None,
    )


def grouping_fields(dimension: CalendarDimension, frame: pd.DataFrame) -> dict[str, Any]:
    """What the presentation needs to label the groups: the output name, and for holiday names
    the place and years (to show the package's French names)."""
    fields: dict[str, Any] = {"calendar": dimension.output}
    if dimension.output in HOLIDAY_OUTPUTS and dimension.country is not None:
        years = calendar_dates(frame[dimension.source]).dt.year.dropna().unique()
        fields["holiday_place"] = {
            "country": dimension.country,
            "region": dimension.region,
            "years": sorted(int(y) for y in years),
        }
    return fields


def _years(dimension: CalendarDimension, days: pd.Series) -> pd.Series:
    """The year each day counts in: a season's year starts in December (December 2025 and
    January 2026 are the same winter), so one season of one year is never "pooled"."""
    if dimension.output == "season":
        return (days + pd.DateOffset(months=1)).dt.year
    return days.dt.year


def normalise_reason(
    dimension: CalendarDimension, frame: pd.DataFrame, keys: pd.Series
) -> NormaliseReason | None:
    """Why a sum or count by this dimension is compared per day (None: totals are fair)."""
    if not dimension.per_day or frame.empty:
        return None
    if dimension.output in ALWAYS_PER_DAY:
        return "unequal_days"  # days and holidays are compared per day, whatever the counts
    days = calendar_dates(frame[dimension.source])
    if dimension.output in TIME_OF_YEAR:
        years = _years(dimension, days).groupby(keys, dropna=True, sort=False).nunique()
        if bool((years > 1).any()):
            return "pooled_years"
    counts = days.groupby(keys, dropna=True, sort=False).nunique()
    if counts.nunique() > 1:
        return "unequal_days"
    return None


def pooled(dimension: CalendarDimension, frame: pd.DataFrame, keys: pd.Series) -> dict[str, Any]:
    """For pooled_years: the groups holding more than one year (in calendar order) and the
    years, for the app's sentence ("June to November appear in both 2025 and 2026")."""
    days = calendar_dates(frame[dimension.source])
    years = _years(dimension, days).groupby(keys, dropna=True, sort=False).nunique()
    several = [k for k in ORDER.get(dimension.output, ()) if years.get(k, 0) > 1]
    all_years = sorted(int(y) for y in days.dt.year.dropna().unique())
    return {"pooled_keys": several, "pooled_years": all_years}


def calendar_order(
    table: pd.DataFrame, dimension: CalendarDimension, *, descending: bool
) -> pd.DataFrame:
    """The groups in calendar order with a rank by value (ties by calendar order)."""
    order = {k: i for i, k in enumerate(ORDER[dimension.output])}
    position = table["key"].map(lambda k: order.get(k, len(order)))
    ordered = table.assign(_pos=position).sort_values("_pos", kind="stable")
    values = ordered["value"].astype(float)
    ranks = values.rank(method="first", ascending=not descending, na_option="bottom")
    ordered = ordered.assign(rank=ranks.astype(int)).drop(columns="_pos").reset_index(drop=True)
    columns = ["rank", *[c for c in ordered.columns if c != "rank"]]
    return ordered[columns]


def _holiday_dates(dimension: CalendarDimension, first: Any, last: Any) -> set[Any]:
    import holidays  # offline package; only for counting holidays without sales

    if dimension.country is None or not (first.year >= 1901 and last.year <= 2099):
        return set()  # Enrich refuses holidays outside these years (calendar.years_supported)
    entity = holidays.country_holidays(
        dimension.country,
        subdiv=dimension.region,
        years=range(first.year, last.year + 1),
        categories=("public",),
    )
    return {d for d in entity if first <= d <= last}


def day_counts(
    dimension: CalendarDimension, frame: pd.DataFrame, keys: pd.Series
) -> dict[str, int]:
    """Days behind a per-day comparison, for the app's sentences: days with sales, calendar
    days of that span without any (not counted in the averages) and, for holiday columns, the
    flagged days and the public holidays without sales (closed days, for example)."""
    days = calendar_dates(frame[dimension.source]).dropna()
    if days.empty:
        return {}
    with_sales = {d.date() for d in days}
    first, last = min(with_sales), max(with_sales)
    span = (last - first).days + 1
    counts = {"with_sales": len(with_sales), "without_sales": span - len(with_sales)}
    if dimension.output in HOLIDAY_OUTPUTS:
        flags = keys.loc[days.index]
        flagged = flags.notna() & (flags != False)  # noqa: E712 - True, or a holiday's name
        counts["flagged_days"] = int(days[flagged.astype(bool)].dt.date.nunique())
        if dimension.output != "is_holiday_week":
            missing = _holiday_dates(dimension, first, last) - with_sales
            counts["holidays_without_sales"] = len(missing)
    return counts


def per_day(
    table: pd.DataFrame, frame: pd.DataFrame, keys: pd.Series, data: DatasetContext
) -> None:
    """Divide each group's value by its distinct days with rows, in place (adds "days").

    Used by group_by_dimension (normalise "per_day" on any dimension, calendar or not, and
    calendar groups switched to per day) and by top_bottom_n (calendar groups switched to per
    day). A group with no dated row gets no value rather than a division by zero.
    """
    days_column = date_column(data).column_name
    days = calendar_dates(frame[days_column]).groupby(keys, dropna=False, sort=False).nunique()
    table["days"] = days.to_numpy()
    table["value"] = table["value"].astype(float) / table["days"].where(table["days"] > 0)
