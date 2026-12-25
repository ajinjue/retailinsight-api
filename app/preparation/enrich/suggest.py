"""The Enrich tab's suggestions (PRD 10.8): which enrichment steps to offer, ticked when they
can run and blocked with what to fix otherwise. Each step is measured with the registry's
run_step on the current frame (app/preparation/enrich/registry.py)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pandas as pd

from app.analytics.params import effective_role
from app.preparation.enrich import calendar, measures
from app.preparation.enrich.registry import (
    DATE_TYPES,
    MEASURE_STEPS,
    NUMBER_TYPES,
    EnrichSettings,
    StepRun,
    _blocked,
    _own_of,
    new_column_count,
    recorded_place,
    run_step,
    size_problem,
    source_date_column,
    stale_columns,
    step_problem,
)
from app.schemas.datasets import DatasetColumn
from app.schemas.preparation import (
    AddCalendarFeatures,
    AddDateParts,
    AddGrossMargin,
    AddNetSales,
    AddUnitPrice,
    AddValueBands,
    Blocked,
    EnrichStep,
    StepChoice,
    StepRequirement,
    SuggestedStep,
)


def _needs(step: EnrichStep, columns: Sequence[DatasetColumn], settings: EnrichSettings) -> bool:
    """Whether the step adds something: its columns are missing, or they are stale (calendar
    features built for another place or holidays version; a money column whose inputs changed
    role)."""
    own = [c for c in columns if c.column_name in set(_own_of(step, columns).values())]
    if not own:
        return True
    derivation = own[0].derivation or {}
    if isinstance(step, MEASURE_STEPS):
        stale = stale_columns(columns, settings.resolution)
        return any(c.column_name in stale for c in own)
    if not isinstance(step, AddCalendarFeatures):
        return False
    place = settings.resolution.place
    if place is None:
        return True  # shown blocked: the profile must be fixed first
    recorded = recorded_place(derivation)
    if recorded is None or recorded.codes() != place.codes():
        return True
    return derivation.get("holidays_version") != calendar.package_version()


def _effect_fields(run: StepRun) -> dict[str, Any]:
    effect = run.effect
    return {
        "rows": effect.rows_changed,
        "added_columns": effect.added_columns,
        "calendar": effect.calendar,
        "money": effect.money,
        "bands": effect.bands,
    }


def _blocked_step(step: EnrichStep, blocked: Blocked) -> SuggestedStep:
    return SuggestedStep(step=step, group="enrich", selected=False, rows=0, blocked=blocked)


def _suggest(
    frame: pd.DataFrame,
    step: EnrichStep,
    columns: Sequence[DatasetColumn],
    settings: EnrichSettings,
    ticked: list[EnrichStep],
    *,
    selected: bool = True,
) -> SuggestedStep:
    """The step measured on the frame, ticked (selected) when it can run, else blocked."""
    blocked = step_problem(step, columns, frame, settings)
    if blocked is None and selected:
        added = new_column_count([*ticked, step], columns, settings)
        blocked = size_problem(len(frame), len(frame.columns) + added, settings)
    if blocked is not None:
        return _blocked_step(step, blocked)
    run = run_step(frame, step, columns, settings)
    if selected:
        ticked.append(step)
    return SuggestedStep(step=step, group="enrich", selected=selected, **_effect_fields(run))


def _choice(
    frame: pd.DataFrame,
    step: EnrichStep,
    columns: Sequence[DatasetColumn],
    settings: EnrichSettings,
) -> StepChoice | None:
    if step_problem(step, columns, frame, settings) is not None:
        return None
    return StepChoice(step=step, money=run_step(frame, step, columns, settings).effect.money)


def _net_sales_suggestion(
    frame: pd.DataFrame, revenue: str, columns: Sequence[DatasetColumn], settings: EnrichSettings
) -> SuggestedStep:
    """Unticked, with no definition: the user chooses between the two ready choices."""
    discount = measures.role_column(columns, "discount")
    step = AddNetSales(operation="add_net_sales", column=revenue, discount_column=discount)
    options: list[EnrichStep] = []
    if discount is not None:
        options.append(step.model_copy(update={"definition": "subtract_discount"}))
    options.append(AddNetSales(operation="add_net_sales", column=revenue, definition="already_net"))
    choices = [c for o in options if (c := _choice(frame, o, columns, settings)) is not None]
    return SuggestedStep(step=step, group="enrich", selected=False, rows=0, choices=choices)


def _margin_suggestion(
    frame: pd.DataFrame,
    revenue: str,
    columns: Sequence[DatasetColumn],
    settings: EnrichSettings,
    ticked: list[EnrichStep],
) -> SuggestedStep:
    """On net sales by default. Without net sales yet it needs the net sales step (requires),
    and is unticked; gross revenue is a ready choice."""
    cost = measures.role_column(columns, "cost")
    if cost is None:
        step = AddGrossMargin.model_construct(
            operation="add_gross_margin", column=revenue, cost_column="", basis="net_sales"
        )
        return _blocked_step(step, _blocked("no_cost_column", settings.locale))
    step = AddGrossMargin(operation="add_gross_margin", column=revenue, cost_column=cost)
    on_revenue = _choice(frame, step.model_copy(update={"basis": "revenue"}), columns, settings)
    choices = [on_revenue] if on_revenue is not None else []
    if measures.net_sales_column(revenue, columns, {}) is None:
        return SuggestedStep(
            step=step,
            group="enrich",
            selected=False,
            rows=0,
            choices=choices,
            requires=[StepRequirement(operation="add_net_sales", column=revenue)],
        )
    has_margin = any(
        not c.is_derived and effective_role(c) in ("profit", "margin") for c in columns
    )
    found = _suggest(frame, step, columns, settings, ticked, selected=not has_margin)
    return found.model_copy(update={"choices": choices})


def _unit_price_suggestion(
    frame: pd.DataFrame,
    revenue: str,
    columns: Sequence[DatasetColumn],
    settings: EnrichSettings,
    ticked: list[EnrichStep],
) -> SuggestedStep:
    """Ticked unless the file already has a unit price column."""
    quantity = measures.role_column(columns, "quantity")
    if quantity is None:
        step = AddUnitPrice.model_construct(
            operation="add_unit_price", column=revenue, quantity_column=""
        )
        return _blocked_step(step, _blocked("no_quantity_column", settings.locale))
    step = AddUnitPrice(operation="add_unit_price", column=revenue, quantity_column=quantity)
    has_price = measures.role_column(columns, "unit_price") is not None
    return _suggest(frame, step, columns, settings, ticked, selected=not has_price)


def _measure_suggestions(
    frame: pd.DataFrame,
    columns: Sequence[DatasetColumn],
    settings: EnrichSettings,
    ticked: list[EnrichStep],
) -> list[SuggestedStep]:
    """Net sales, unit price, gross margin and value bands of the revenue column."""
    revenue = measures.role_column(columns, "revenue")
    if revenue is None:
        numbers = [c.column_name for c in columns if c.inferred_type in NUMBER_TYPES]
        step = AddNetSales(
            operation="add_net_sales", column=(numbers or [columns[0].column_name])[0]
        )
        return [_blocked_step(step, _blocked("no_revenue_column", settings.locale))]
    found: list[SuggestedStep] = []
    net = AddNetSales(operation="add_net_sales", column=revenue)
    if _needs(net, columns, settings):
        found.append(_net_sales_suggestion(frame, revenue, columns, settings))
    price = AddUnitPrice.model_construct(
        operation="add_unit_price", column=revenue, quantity_column=""
    )
    if _needs(price, columns, settings):
        found.append(_unit_price_suggestion(frame, revenue, columns, settings, ticked))
    margin = AddGrossMargin.model_construct(
        operation="add_gross_margin", column=revenue, cost_column="", basis="net_sales"
    )
    if _needs(margin, columns, settings):
        found.append(_margin_suggestion(frame, revenue, columns, settings, ticked))
    bands_step = AddValueBands(operation="add_value_bands", column=revenue)
    if _needs(bands_step, columns, settings):
        found.append(_suggest(frame, bands_step, columns, settings, ticked, selected=False))
    return found


def suggestions(
    frame: pd.DataFrame, columns: Sequence[DatasetColumn], settings: EnrichSettings
) -> list[SuggestedStep]:
    """The enrichment steps for the Enrich tab, ticked when they can run, else blocked with
    what to fix. A step whose columns exist and are current is not suggested again. Date
    steps come first, then net sales, unit price, gross margin and value bands."""
    source = source_date_column(columns, frame)
    column = source or next(
        (c.column_name for c in columns if c.inferred_type in DATE_TYPES), columns[0].column_name
    )
    found: list[SuggestedStep] = []
    ticked: list[EnrichStep] = []  # the suggestions ticked so far: applied together
    steps: list[EnrichStep] = [
        AddDateParts(operation="add_date_parts", column=column),
        AddCalendarFeatures(operation="add_calendar_features", column=column),
    ]
    for step in steps:
        if _needs(step, columns, settings):
            found.append(_suggest(frame, step, columns, settings, ticked))
    return found + _measure_suggestions(frame, columns, settings, ticked)
