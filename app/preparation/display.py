"""Display strings for preparation suggestions and effects, formatted by app/presentation/
format.py for the business locale and currency (counts stay numbers; the website shows these
strings for values: a fill value, sales removed and its share, dates read each way)."""

from __future__ import annotations

from collections.abc import Sequence

from app.presentation.format import (
    format_bool,
    format_count,
    format_currency,
    format_date,
    format_number,
    format_percent,
)
from app.schemas.datasets import CellValue, DatasetColumn
from app.schemas.preparation import (
    DateCounts,
    DropCounts,
    FillCounts,
    FillMissing,
    StepEffect,
    SuggestedStep,
)

MONEY_ROLES = frozenset(
    {"revenue", "net_revenue", "unit_price", "discount", "cost", "profit", "margin"}
)


class Displays:
    def __init__(self, columns: Sequence[DatasetColumn], locale: str, currency: str) -> None:
        self.locale, self.currency = locale, currency
        self.roles = {c.column_name: c.confirmed_role or c.suggested_role for c in columns}

    def value(self, column: str, value: CellValue) -> str | None:
        if value is None:
            return None
        if isinstance(value, bool):
            return format_bool(value, self.locale)
        if isinstance(value, int | float):
            if self.roles.get(column) in MONEY_ROLES:
                return format_currency(value, self.locale, self.currency)
            if isinstance(value, int):
                return format_count(value, self.locale)
            return format_number(value, self.locale)
        return value

    def fill(self, column: str, counts: FillCounts | None) -> FillCounts | None:
        if counts is None:
            return None
        return counts.model_copy(update={"fill_display": self.value(column, counts.fill_value)})

    def drop(self, counts: DropCounts | None) -> DropCounts | None:
        if counts is None or counts.sales_removed is None:
            return counts
        share = None
        if counts.sales_total:
            share = format_percent(100 * counts.sales_removed / counts.sales_total, self.locale)
        return counts.model_copy(
            update={
                "sales_removed_display": format_currency(
                    counts.sales_removed, self.locale, self.currency
                ),
                "sales_share_display": share,
            }
        )

    def dates(self, counts: DateCounts | None) -> DateCounts | None:
        if counts is None:
            return None
        readings = [
            r.model_copy(
                update={
                    "day_first_display": format_date(r.day_first, self.locale),
                    "month_first_display": format_date(r.month_first, self.locale),
                }
            )
            for r in counts.readings
        ]
        return counts.model_copy(update={"readings": readings})

    def suggestion(self, s: SuggestedStep) -> SuggestedStep:
        column = s.step.column if isinstance(s.step, FillMissing) else ""
        options = [
            o.model_copy(update={"fill": self.fill(o.step.column, o.fill)}) for o in s.fill_options
        ]
        return s.model_copy(
            update={
                "fill": self.fill(column, s.fill),
                "fill_options": options,
                "drop": self.drop(s.drop),
                "dates": self.dates(s.dates),
            }
        )

    def effect(self, e: StepEffect) -> StepEffect:
        column = e.columns[0] if e.columns else ""
        return e.model_copy(update={"fill": self.fill(column, e.fill), "drop": self.drop(e.drop)})
