"""Comparison periods for the routing context (owner decision 2026-12-16).

The presets (last_month, last_quarter, month_to_date, ...) are the first choice for a period.
These periods are only for what no preset covers: the other side of a comparison, or a
quarter so far. The app computes them, so the model copies dates instead of doing calendar
arithmetic. They use the same resolver, date column and anchor setting as the tools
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
A month-end anchor always matches a month end (Nov 30 -> Oct 31 and Aug 31; Feb 28 ->
Nov 30), in either anchor mode, so no days are dropped.

Without a usable date column there is no block (None).
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta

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


def calendar_periods(anchor: date, *, anchor_mode: AnchorMode) -> dict[str, tuple[date, date]]:
    """The comparison periods' calendar dates for an anchor (before clipping to the data)."""
    data = anchor_mode == "data"
    month_finished = data and is_month_end(anchor)
    quarter_finished = data and is_quarter_end(anchor)
    lm_start, lm_end = last_month(anchor, finished_anchor=data)
    lq_start, lq_end = last_quarter(anchor, finished_anchor=data)
    before_lm_end = lm_start - timedelta(days=1)
    before_lq_end = lq_start - timedelta(days=1)
    return {
        "previous_month_same_days": _before(anchor, 1, finished=month_finished),
        "previous_quarter_same_days": _before(anchor, 3, finished=quarter_finished),
        "this_quarter_so_far": (_quarter_start(anchor), anchor),
        "month_before_last_month": (_month_start(before_lm_end), before_lm_end),
        "quarter_before_last_quarter": (_quarter_start(before_lq_end), before_lq_end),
        "last_month_a_year_earlier": _year_earlier(lm_start, lm_end),
        "last_quarter_a_year_earlier": _year_earlier(lq_start, lq_end),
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
