"""What the routing call is shown (app/ai/orchestrator.py): the question, the business
profile, the dataset's columns and samples, today's date in the business time zone and the
dates the data covers, the conversation so far, the comparison periods (the real calendar,
owner decision 2026-12-28), the question's literal calendar words, and the dates a clicked
button chose (now, or in an earlier turn a follow-up keeps)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.ai.context import BusinessProfile, RoutingInput, Turn
from app.ai.literal_days import Continuation, LiteralPeriods, calendar_days, days_from, find
from app.analytics.params import (
    DatasetContext,
    ParameterError,
    calendar_dates,
    date_column,
    resolve_time_zone,
)
from app.analytics.periods import comparison_periods
from app.db.repositories.business_profiles import ProfileText
from app.db.repositories.messages import SavedTurn
from app.frames import LoadedDataset

LAST_RESULT_FIELDS = ("tool_name", "kind", "headline", "period")


@dataclass(frozen=True)
class QuestionDates:
    """The question's calendar: its one reading of the clock, its literal words, a clicked
    button, and an earlier click a follow-up keeps the dates of."""

    now: datetime
    literal: LiteralPeriods | None = None
    continuation: Continuation | None = None
    earlier: Continuation | None = None


def build_routing_input(
    question: str,
    loaded: LoadedDataset,
    turns: list[SavedTurn],
    profile: ProfileText | None,
    dates: QuestionDates,
) -> RoutingInput:
    now, literal, continuation, earlier = (
        dates.now,
        dates.literal,
        dates.continuation,
        dates.earlier,
    )
    business = loaded.business
    coverage = data_coverage(loaded)
    zone, _ = resolve_time_zone(business.time_zone)
    return RoutingInput(
        question=question,
        business=(
            BusinessProfile(
                business_name=profile.business_name,
                business_type=profile.business_type,
                industry=profile.industry,
                sales_channels=profile.sales_channels,
                country=profile.country,
                region=profile.region,
                currency=business.currency,
                locale=business.locale,
                time_zone=business.time_zone,
                product_categories=profile.product_categories,
                goals=profile.goals,
            )
            if profile is not None
            else BusinessProfile(
                currency=business.currency,
                locale=business.locale,
                time_zone=business.time_zone,
            )
        ),
        dataset_name=loaded.version.name,
        row_count=loaded.version.row_count or len(loaded.frame),
        columns=loaded.columns,
        today=now.astimezone(zone).date(),
        data_covers=coverage,
        samples=column_samples(loaded.version.profile_json),
        turns=[Turn(role=t.role, text=t.content) for t in turns],
        last_result=last_result(turns),
        # The same resolver, date column, anchor setting and clock as the tools.
        periods=comparison_periods(
            DatasetContext(columns=loaded.columns, frame=loaded.frame),
            anchor="today",
            time_zone=business.time_zone,
            now=now,
        ),
        calendar_days=literal.context() if literal else None,
        chosen_period=continuation.routing() if continuation else None,
        earlier_chosen_period=earlier.routing() if earlier else None,
    )


def data_coverage(loaded: LoadedDataset) -> tuple[date, date] | None:
    """The first and last dates in the data's date column; None without dates."""
    try:
        column = date_column(DatasetContext(columns=loaded.columns, frame=loaded.frame))
    except ParameterError:
        return None
    days = calendar_dates(loaded.frame[column.column_name]).dropna()
    if days.empty:
        return None
    return days.min().date(), days.max().date()


def literal_periods(question: str, loaded: LoadedDataset, now: datetime) -> LiteralPeriods | None:
    """The question's literal words with their real dates (business time zone), or None."""
    found = find(question)
    coverage = data_coverage(loaded) if found else None
    if found is None or coverage is None:
        return None
    first, last = coverage
    return LiteralPeriods(
        found=found,
        real=calendar_days(now, loaded.business.time_zone),
        anchor=days_from(last),  # anchor="data": relative periods count from the last date
        data_start=first,
        data_end=last,
    )


def column_samples(profile_json: dict[str, Any] | None) -> dict[str, list[Any]]:
    columns = (profile_json or {}).get("columns")
    if not isinstance(columns, list):
        return {}
    samples: dict[str, list[Any]] = {}
    for column in columns:
        if isinstance(column, dict) and isinstance(column.get("name"), str):
            values = column.get("sample_values")
            samples[column["name"]] = list(values) if isinstance(values, list) else []
    return samples


def last_result(turns: list[SavedTurn]) -> str | None:
    """A short summary of the previous answer (tool, kind, headline, period)."""
    for turn in reversed(turns):
        saved = turn.answer_json
        if turn.role != "assistant" or not saved:
            continue
        result = saved.get("result") or {}
        summary = {
            "tool_name": result.get("tool_name"),
            "kind": saved.get("kind"),
            "headline": (saved.get("answer") or {}).get("headline"),
            "period": (result.get("display") or {}).get("date_range"),
        }
        return json.dumps({k: summary[k] for k in LAST_RESULT_FIELDS if summary[k]})
    return None
