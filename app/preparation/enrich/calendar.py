"""add_calendar_features (PRD 10.8): public holidays, holiday weeks and seasons.

Holidays come from the offline holidays package (no external service, key or cost) for the
business country and region resolved by place.py, "public" category only (so Ontario's Civic
Holiday, an optional holiday, is not flagged). A holiday week is an ISO week (Monday to
Sunday) that holds at least one public holiday. Seasons are meteorological (December to
February is winter in the north) and only for countries of a reviewed list whose whole
territory has temperate seasons on one side of the equator; elsewhere season is not added and
the preview says why (never guessed).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from importlib import metadata
from typing import Literal

import holidays
import pandas as pd

from app.preparation.enrich.place import Place

Hemisphere = Literal["north", "south"]
CATEGORIES = ("public",)
OUTPUTS = ("is_public_holiday", "holiday_name", "is_holiday_week", "season")
# Holidays are computed for these years only (security review L1: a file dated 1678 to 2261
# would make every request build centuries of holidays; lunisolar calendars are tabulated for
# about 1901-2099). Calendar features are refused outside them (registry.step_problem).
FIRST_YEAR, LAST_YEAR = 1901, 2099
MAX_YEARS = 30


def years_supported(first: date, last: date) -> bool:
    return (
        first.year >= FIRST_YEAR and last.year <= LAST_YEAR and (last.year - first.year < MAX_YEARS)
    )


SEASONS = ("winter", "spring", "summer", "autumn")
# Reviewed list (owner decision 2026-12-22): countries with four temperate seasons. Tropical
# countries and countries spanning climates on both sides (Brazil, Mexico, India) are left out.
_NORTH = frozenset(
    [
        "AD",
        "AL",
        "AM",
        "AT",
        "AZ",
        "BA",
        "BE",
        "BG",
        "BY",
        "CA",
        "CH",
        "CN",
        "CY",
        "CZ",
        "DE",
        "DK",
        "EE",
        "ES",
        "FI",
        "FR",
        "GB",
        "GE",
        "GR",
        "HR",
        "HU",
        "IE",
        "IS",
        "IT",
        "JP",
        "KG",
        "KR",
        "KZ",
        "LI",
        "LT",
        "LU",
        "LV",
        "MC",
        "MD",
        "ME",
        "MK",
        "MN",
        "MT",
        "NL",
        "NO",
        "PL",
        "PT",
        "RO",
        "RS",
        "RU",
        "SE",
        "SI",
        "SK",
        "SM",
        "TJ",
        "TM",
        "TR",
        "UA",
        "US",
        "UZ",
        "VA",
    ]
)
_SOUTH = frozenset(["AR", "AU", "CL", "LS", "NZ", "UY", "ZA"])
_SEASON_OF_MONTH = {12: 0, 1: 0, 2: 0, 3: 1, 4: 1, 5: 1, 6: 2, 7: 2, 8: 2, 9: 3, 10: 3, 11: 3}
FORMULAS = {
    "is_public_holiday": "true when {source} is a public holiday in {place}",
    "holiday_name": "the public holiday's name in {place} on {source}, empty on other days",
    "is_holiday_week": "true when the ISO week (Monday to Sunday) of {source} holds a public "
    "holiday in {place}",
    "season": "the meteorological season of {source} in the {hemisphere}ern hemisphere "
    "(winter is December to February in the north)",
}


def package_version() -> str:
    return metadata.version("holidays")


def hemisphere(country: str) -> Hemisphere | None:
    if country in _NORTH:
        return "north"
    if country in _SOUTH:
        return "south"
    return None


def holiday_days(place: Place, first: date, last: date) -> dict[date, str]:
    """The public holidays from first to last (inclusive), with their English names."""
    entity = holidays.country_holidays(
        place.country,
        subdiv=place.region,
        years=range(first.year, last.year + 1),
        categories=CATEGORIES,
    )
    return {day: str(name) for day, name in sorted(entity.items()) if first <= day <= last}


def french_names(place: Place, days: list[date]) -> dict[date, str]:
    """The package's French names of these holidays, when it has them (else empty)."""
    entity = holidays.country_holidays(place.country, subdiv=place.region)
    if "fr" not in (getattr(entity, "supported_languages", ()) or ()):
        return {}
    years = sorted({d.year for d in days})
    french = holidays.country_holidays(
        place.country, subdiv=place.region, years=years, categories=CATEGORIES, language="fr"
    )
    return {d: str(french[d]) for d in days if d in french}


@dataclass(frozen=True)
class Calendar:
    columns: dict[str, pd.Series]
    holidays: dict[date, str]  # in the data's date range
    hemisphere: Hemisphere | None


def derive(days: pd.Series, place: Place) -> Calendar:
    """days: each row's calendar date as a midnight timestamp, NaT when the row has none."""
    dated = days.notna()
    present = days[dated]
    if present.empty:
        empty = pd.Series(pd.NA, index=days.index, dtype="boolean")
        text = pd.Series(None, index=days.index, dtype=object)
        columns = {"is_public_holiday": empty, "holiday_name": text, "is_holiday_week": empty}
        half = hemisphere(place.country)
        if half is not None:
            columns["season"] = text
        return Calendar(columns, {}, half)
    first, last = present.min().date(), present.max().date()
    # Holiday weeks look a week beyond the data on each side.
    around = holiday_days(
        place, date.fromordinal(first.toordinal() - 7), date.fromordinal(last.toordinal() + 7)
    )
    in_range = {d: n for d, n in around.items() if first <= d <= last}
    as_dates = days.dt.date
    names = as_dates.map(lambda d: around.get(d), na_action="ignore").astype(object)
    holiday_flag = names.notna()
    iso = days.dt.isocalendar()
    week_keys = list(zip(iso["year"], iso["week"], strict=True))
    holiday_weeks = {tuple(d.isocalendar())[:2] for d in around}
    in_week = pd.Series([k in holiday_weeks for k in week_keys], index=days.index)
    columns = {
        "is_public_holiday": pd.Series(holiday_flag, dtype="boolean").where(dated, pd.NA),
        "holiday_name": names.where(holiday_flag & dated, None),
        "is_holiday_week": pd.Series(in_week, dtype="boolean").where(dated, pd.NA),
    }
    half = hemisphere(place.country)
    if half is not None:
        index = days.dt.month.map(_SEASON_OF_MONTH, na_action="ignore")
        if half == "south":
            index = (index + 2) % 4
        season = index.map(lambda i: SEASONS[int(i)], na_action="ignore").astype(object)
        columns["season"] = season.where(dated, None)
    return Calendar(columns, in_range, half)
