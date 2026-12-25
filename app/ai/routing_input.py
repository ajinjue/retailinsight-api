"""What the routing call is shown (app/ai/orchestrator.py): the question, the business
profile, the dataset's columns, samples and date anchor, the conversation so far, the
comparison periods and the question's literal calendar words."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

from app.ai.context import BusinessProfile, RoutingInput, Turn
from app.ai.literal_days import Continuation, LiteralPeriods, calendar_days, days_from, find
from app.analytics.params import DatasetContext, ParameterError, calendar_dates, date_column
from app.analytics.periods import comparison_periods
from app.db.repositories.business_profiles import ProfileText
from app.db.repositories.messages import SavedTurn
from app.frames import LoadedDataset

LAST_RESULT_FIELDS = ("tool_name", "kind", "headline", "period")


def build_routing_input(
    question: str,
    loaded: LoadedDataset,
    turns: list[SavedTurn],
    profile: ProfileText | None,
    literal: LiteralPeriods | None,
    continuation: Continuation | None,
) -> RoutingInput:
    business = loaded.business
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
        anchor_date=data_anchor(loaded),
        samples=column_samples(loaded.version.profile_json),
        turns=[Turn(role=t.role, text=t.content) for t in turns],
        last_result=last_result(turns),
        # The same resolver, date column and anchor setting as the tools (ToolContext's
        # default anchor, "data").
        periods=comparison_periods(
            DatasetContext(columns=loaded.columns, frame=loaded.frame),
            time_zone=business.time_zone,
        ),
        calendar_days=literal.context() if literal else None,
        chosen_period=continuation.routing() if continuation else None,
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


def data_anchor(loaded: LoadedDataset) -> date | None:
    coverage = data_coverage(loaded)
    return coverage[1] if coverage else None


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
