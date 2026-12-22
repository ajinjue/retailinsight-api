"""add_date_parts (PRD 10.8): year, quarter, month, ISO week, day of the week and weekend.

Values are stored as locale-free English text and nullable booleans (the presentation layer
labels and orders them); a row without a date gets an empty value in every derived column,
never False.
"""

from __future__ import annotations

import pandas as pd

from app.analytics.calendar_groups import MONTHS, WEEKDAYS

QUARTERS = ("Q1", "Q2", "Q3", "Q4")
OUTPUTS = ("year", "quarter", "month", "week", "day_of_week", "is_weekend")
FORMULAS = {
    "year": "the calendar year of {source}",
    "quarter": "the calendar quarter of {source} (Q1 = January to March)",
    "month": "the month of {source} (January to December, any year)",
    "week": "the ISO week of {source} (weeks start on Monday, for example 2026-W07)",
    "day_of_week": "the day of the week of {source} (Monday to Sunday)",
    "is_weekend": "true when {source} is a Saturday or a Sunday",
}


def _text(values: pd.Series, dated: pd.Series) -> pd.Series:
    return values.astype(object).where(dated, None)


def derive(days: pd.Series) -> dict[str, pd.Series]:
    """days: each row's calendar date as a midnight timestamp, NaT when the row has none."""
    dated = days.notna()
    iso = days.dt.isocalendar()
    week = iso["year"].astype("string") + "-W" + iso["week"].astype("string").str.zfill(2)
    weekday = days.dt.day_of_week
    weekend = pd.Series((weekday >= 5).to_numpy(), index=days.index, dtype="boolean")
    return {
        "year": _text(days.dt.year.astype("Int64").astype("string"), dated),
        "quarter": _text("Q" + days.dt.quarter.astype("Int64").astype("string"), dated),
        "month": _text(days.dt.month.map(lambda m: MONTHS[int(m) - 1], na_action="ignore"), dated),
        "week": _text(week, dated),
        "day_of_week": _text(weekday.map(lambda d: WEEKDAYS[int(d)], na_action="ignore"), dated),
        "is_weekend": weekend.where(dated, pd.NA),
    }
