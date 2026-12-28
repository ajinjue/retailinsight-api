"""Comparison periods for the routing context, and calendar units for relative periods.

Owner decisions 2026-12-16 and 2026-12-28: in chat questions, relative periods are the real
calendar in the business time zone (anchor="today"); the data-anchored mode (anchor="data",
the latest date in the data) remains for the app's own buttons (the latest period in the
data), CSV exports of answers saved before 2026-12-28 and /api/analyze.

The presets (last_month, last_quarter, month_to_date, ...) are the first choice for a period.
These periods are only for what no preset covers: the other side of a comparison, a quarter
so far, or a week or year. The app computes them, so the model copies dates instead of doing
calendar arithmetic. They use the same resolver, date column and anchor setting as the tools
(resolve_date_range), and each is marked when it lies fully or partly outside the data.

Each name says what the period covers (renamed after the first v6 runs, where the model
read "quarter_before_this_quarter", a same-day span, as a whole quarter: F01):
- previous_month_same_days: the month before the anchor's month, over the same days as
  month_to_date (the whole month when the anchor's month is finished; otherwise the same
  day span, the day limited to the shorter month: Mar 1-30 gives Feb 1-28, or 29 in a leap
  year). "This month vs last month" is month_to_date against this period, never last_month
  (at a month end last_month IS this month).
- previous_quarter_same_days: the same, for this_quarter_so_far against the quarter before.
- this_quarter_so_far: the anchor's quarter up to the anchor (no preset covers it).
- month_before_last_month: the whole month before the month last_month resolves to.
- quarter_before_last_quarter: the whole quarter before the quarter last_quarter resolves to.
- last_month_a_year_earlier / last_quarter_a_year_earlier: the month or quarter that
  last_month or last_quarter resolves to, one year earlier.
- this_week_so_far, last_week, previous_week_same_days, week_before_last_week: weeks from
  Monday, like the week grain and "this week".
- last_year, previous_year_same_days (year_to_date's days one year earlier; Feb 29 gives
  Feb 28), year_before_last_year.
A month-end anchor always matches a month end (Nov 30 -> Oct 31 and Aug 31; Feb 28 ->
Nov 30), in either anchor mode, so no days are dropped.

Without a usable date column there is no block (None).
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from typing import Literal

from app.analytics.params import (
    AnchorMode,
    DatasetContext,
    DateRange,
    ParameterError,
    is_month_end,
    is_quarter_end,
    last_month,
    last_quarter,
    resolve_date_range,
)

Unit = Literal["day", "week", "month", "quarter", "year"]
UNITS: tuple[Unit, ...] = ("day", "week", "month", "quarter", "year")
_MONTHS: dict[Unit, int] = {"month": 1, "quarter": 3, "year": 12}

NO_DATA = " (no data)"
PARTLY_OUTSIDE = " (partly outside the data)"


def _back(day: date, months: int) -> date:
    """The same day the given number of months earlier, limited to that month's length."""
    total = day.year * 12 + (day.month - 1) - months
    year, month = divmod(total, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _quarter_start(day: date) -> date:
    return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)


def _year_earlier(start: date, end: date) -> tuple[date, date]:
    """A whole month or quarter one year earlier (the end is the month's real last day)."""
    return _back(start, 12), _month_end(_back(end, 12))


def _before(anchor: date, months: int, *, finished: bool) -> tuple[date, date]:
    """The month (months=1) or quarter (3) before the anchor's: whole when the anchor's period
    is finished, otherwise the same day span (day limited to the shorter month).

    A month-end anchor matches the month end the given number of months earlier (Nov 30 ->
    Aug 31, Feb 28 -> Nov 30), in either anchor mode; the same day number would drop days."""
    if finished:
        end = (_month_start(anchor) if months == 1 else _quarter_start(anchor)) - timedelta(days=1)
    elif is_month_end(anchor):
        end = _month_end(_back(anchor, months))
    else:
        end = _back(anchor, months)
    start = _month_start(end) if months == 1 else _quarter_start(end)
    return start, end


# ----- calendar units (weeks start on Monday) -----


def unit_start(day: date, unit: Unit) -> date:
    """The first day of the day's week, month, quarter or year (the day itself for "day")."""
    if unit == "day":
        return day
    if unit == "week":
        return day - timedelta(days=day.weekday())
    if unit == "month":
        return _month_start(day)
    if unit == "quarter":
        return _quarter_start(day)
    return date(day.year, 1, 1)


def unit_end(day: date, unit: Unit) -> date:
    """The last day of the day's week, month, quarter or year."""
    if unit in ("day", "week"):
        return unit_start(day, unit) + timedelta(days=0 if unit == "day" else 6)
    months = _MONTHS[unit]
    start = unit_start(day, unit)
    return _back(start, -months) - timedelta(days=1)


def is_unit_end(day: date, unit: Unit) -> bool:
    return unit_end(day, unit) == day


def unit_back(day: date, unit: Unit, count: int = 1) -> date:
    """The same day count units earlier (the day limited to a shorter month; a month end
    matches a month end, so Nov 30 gives Oct 31 and Feb 29 gives Feb 28 a year earlier)."""
    if unit == "day":
        return day - timedelta(days=count)
    if unit == "week":
        return day - timedelta(days=7 * count)
    months = _MONTHS[unit] * count
    return _month_end(_back(day, months)) if is_month_end(day) else _back(day, months)


def previous_full(day: date, unit: Unit) -> tuple[date, date]:
    """The whole unit before the day's own."""
    end = unit_start(day, unit) - timedelta(days=1)
    return unit_start(end, unit), end


def same_days_before(start: date, end: date, unit: Unit, count: int = 1) -> tuple[date, date]:
    """A span of a unit (from its first day) moved count units back over the same days: the
    whole earlier unit when the span ends on its unit's last day."""
    earlier_start = unit_start(unit_back(start, unit, count), unit)
    if is_unit_end(end, unit) and start == unit_start(end, unit):
        return earlier_start, unit_end(earlier_start, unit)
    return earlier_start, max(earlier_start, unit_back(end, unit, count))


def calendar_periods(anchor: date, *, anchor_mode: AnchorMode) -> dict[str, tuple[date, date]]:
    """The comparison periods' calendar dates for an anchor (before clipping to the data)."""
    data = anchor_mode == "data"
    month_finished = data and is_month_end(anchor)
    quarter_finished = data and is_quarter_end(anchor)
    lm_start, lm_end = last_month(anchor, finished_anchor=data)
    lq_start, lq_end = last_quarter(anchor, finished_anchor=data)
    before_lm_end = lm_start - timedelta(days=1)
    before_lq_end = lq_start - timedelta(days=1)
    week_start = unit_start(anchor, "week")
    last_week = previous_full(anchor, "week")
    last_year = previous_full(anchor, "year")
    return {
        "previous_month_same_days": _before(anchor, 1, finished=month_finished),
        "previous_quarter_same_days": _before(anchor, 3, finished=quarter_finished),
        "this_quarter_so_far": (_quarter_start(anchor), anchor),
        "month_before_last_month": (_month_start(before_lm_end), before_lm_end),
        "quarter_before_last_quarter": (_quarter_start(before_lq_end), before_lq_end),
        "last_month_a_year_earlier": _year_earlier(lm_start, lm_end),
        "last_quarter_a_year_earlier": _year_earlier(lq_start, lq_end),
        "this_week_so_far": (week_start, anchor),
        "last_week": last_week,
        "previous_week_same_days": same_days_before(week_start, anchor, "week"),
        "week_before_last_week": previous_full(last_week[0], "week"),
        "last_year": last_year,
        "previous_year_same_days": same_days_before(date(anchor.year, 1, 1), anchor, "year"),
        "year_before_last_year": previous_full(last_year[0], "year"),
    }


def comparison_periods(
    data: DatasetContext,
    *,
    anchor: AnchorMode = "data",
    time_zone: str | None = None,
    now: datetime | None = None,
) -> dict[str, str] | None:
    """The periods as "start..end" text, marked when outside the data; None without dates."""
    try:
        reference = resolve_date_range(
            DateRange(preset="month_to_date"), data, anchor=anchor, time_zone=time_zone, now=now
        )
    except ParameterError:
        return None
    out: dict[str, str] = {}
    for name, (start, end) in calendar_periods(reference.anchor_date, anchor_mode=anchor).items():
        resolved = resolve_date_range(
            DateRange(start=start, end=end),
            data,
            column=reference.column,
            anchor=anchor,
            time_zone=time_zone,
            now=now,
        )
        mark = NO_DATA if resolved.empty else PARTLY_OUTSIDE if resolved.partial else ""
        out[name] = f"{start.isoformat()}..{end.isoformat()}{mark}"
    return out
