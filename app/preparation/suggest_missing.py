"""Suggestions for parse_dates, fill_missing and drop_rows_with_missing (PRD 10.8).

Each is measured on the frame the earlier suggested steps leave, as applying them would find
it. Only a lookup fill whose keys never disagree is ticked; median, mode, zero and constant
fills and dropping rows are offered unticked. A date or an identifier is never offered an
invented value, and a d/m date order that the values do not prove is left to the user.
"""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from app.preparation import missing
from app.preparation.steps import _cell
from app.profiling.types import DAY_FIRST, EXACT_DAY_MONTH, MONTH_FIRST, slash_evidence
from app.schemas.datasets import DatasetColumn, DatasetProfile
from app.schemas.preparation import (
    DateCounts,
    DateOrder,
    DateReading,
    DropCounts,
    DropRowsWithMissing,
    FillCounts,
    FillMethod,
    FillMissing,
    FillOption,
    ParseDates,
    SuggestedStep,
)

TEXT_TYPES = frozenset({"string", "category"})
DATE_TYPES = frozenset({"date", "datetime"})
LOOKUP_KEY_ROLES = frozenset({"identifier", "product"})
MAX_READINGS = 5
MAX_LOOKUP_KEYS = 3
_ORDER_NAME: dict[str, DateOrder] = {DAY_FIRST: "day_first", MONTH_FIRST: "month_first"}


def _role(column: DatasetColumn) -> str | None:
    return column.confirmed_role or column.suggested_role


# ----- parse_dates -----


def _readings(present: pd.Series) -> list[DateReading]:
    parts = present.str.extract(EXACT_DAY_MONTH).dropna().astype(int)
    either = parts[(parts[0] <= 12) & (parts[1] <= 12) & (parts[0] != parts[1])]
    readings = []
    for value in present[either.index].drop_duplicates().head(MAX_READINGS):
        day = pd.to_datetime(value, format=DAY_FIRST, errors="coerce")
        month = pd.to_datetime(value, format=MONTH_FIRST, errors="coerce")
        if pd.isna(day) or pd.isna(month):
            continue
        readings.append(
            DateReading(
                value=value, day_first=day.date().isoformat(), month_first=month.date().isoformat()
            )
        )
    return readings


def _failed(values: pd.Series, order: str | None) -> int:
    return int((values.notna() & missing.read_dates(values, order).isna()).sum())


def parse_suggestions(
    frame: pd.DataFrame, profile: DatasetProfile, columns: Sequence[DatasetColumn]
) -> list[SuggestedStep]:
    """Text columns the profiler flagged as mostly dates."""
    flagged = {w.column for w in profile.warnings if w.suggestion == "parse_dates" and w.column}
    found = []
    for c in columns:
        name = c.column_name
        if name not in flagged or c.inferred_type not in TEXT_TYPES or _role(c) == "identifier":
            continue
        values = frame[name]
        present = values.dropna().astype(str).str.strip()
        evidence = slash_evidence(present)
        proven = _ORDER_NAME.get(evidence.proven or "")
        needs_choice = evidence.needs_choice
        dates = DateCounts(
            order_proven=proven,
            ambiguous_values=evidence.ambiguous,
            readings=_readings(present) if evidence.ambiguous else [],
            failed_day_first=_failed(values, "day_first") if evidence.any else 0,
            failed_month_first=_failed(values, "month_first") if evidence.any else 0,
        )
        step = ParseDates(operation="parse_dates", column=name, order=proven)
        if needs_choice:
            found.append(SuggestedStep(step=step, selected=False, rows=len(present), dates=dates))
            continue
        _, effect = missing.parse_dates(frame, step)
        found.append(
            SuggestedStep(
                step=step,
                selected=True,
                rows=effect.rows_changed,
                failed_values=effect.failed_values,
                dates=dates,
            )
        )
    return found


# ----- fill_missing -----


def lookup_keys(frame: pd.DataFrame, columns: Sequence[DatasetColumn]) -> list[str]:
    """The key columns a lookup is tried from: at most MAX_LOOKUP_KEYS columns with the
    product or identifier role that repeat, confirmed roles first, then product before
    identifier (security review: suggestions run in the shared parse slot, so the number of
    lookups per call stays bounded)."""
    ranked = sorted(
        (c for c in columns if _role(c) in LOOKUP_KEY_ROLES),
        key=lambda c: (c.confirmed_role is None, _role(c) != "product"),
    )
    keys = []
    for c in ranked:
        if bool(frame[c.column_name].dropna().duplicated().any()):  # else nothing to copy
            keys.append(c.column_name)
        if len(keys) == MAX_LOOKUP_KEYS:
            break
    return keys


def _lookup_options(frame: pd.DataFrame, name: str, keys: Sequence[str]) -> list[FillOption]:
    options = []
    for k in keys:
        if k == name:
            continue
        found = missing.lookup(frame, name, k)
        if found.values.empty:
            continue  # nothing to copy: not worth a choice
        counts = FillCounts(
            filled_values=len(found.values),
            several_values=found.several_values,
            single_row=found.single_row,
            no_value=found.no_value,
        )
        step = FillMissing(operation="fill_missing", column=name, method="lookup", key_column=k)
        options.append(FillOption(step=step, fill=counts))
    return options


def _invented_options(name: str, values: pd.Series, kind: str) -> list[FillOption]:
    methods: list[FillMethod] = (
        ["median", "zero", "mode"] if kind in missing.NUMBER_TYPES else ["mode"]
    )
    blanks = int(values.isna().sum())
    options = []
    for method in methods:
        value = missing.invented_value(values, method, kind, None)
        if value is None:
            continue
        counts = FillCounts(filled_values=blanks, invented_values=blanks, fill_value=_cell(value))
        step = FillMissing(operation="fill_missing", column=name, method=method)
        options.append(FillOption(step=step, fill=counts))
    return options


def fill_suggestions(
    frame: pd.DataFrame, columns: Sequence[DatasetColumn], types: dict[str, str]
) -> list[SuggestedStep]:
    """One row per column with empty cells that may be filled: the lookup when its keys never
    disagree (ticked), else an invented value (unticked), with the other ways as options.
    Rows suggesting a lookup come first."""
    keys = lookup_keys(frame, columns)
    lookups: list[SuggestedStep] = []
    others: list[SuggestedStep] = []
    for c in columns:
        name, role = c.column_name, _role(c)
        kind = types.get(name, c.inferred_type)
        values = frame[name]
        if not bool(values.isna().any()) or role in ("identifier", "date") or kind in DATE_TYPES:
            continue
        found = _lookup_options(frame, name, keys) if kind in TEXT_TYPES else []
        clean = [o for o in found if o.fill.several_values == 0 and o.fill.filled_values > 0]
        invented = (
            _invented_options(name, values, kind)
            if kind in TEXT_TYPES | missing.NUMBER_TYPES
            else []
        )
        if clean:
            best = max(clean, key=lambda o: o.fill.filled_values)
            rest = [o for o in found if o is not best] + invented
            lookups.append(
                SuggestedStep(
                    step=best.step,
                    selected=True,
                    rows=best.fill.filled_values,
                    fill=best.fill,
                    fill_options=rest,
                )
            )
        elif invented:
            first, rest = invented[0], invented[1:]
            others.append(
                SuggestedStep(
                    step=first.step,
                    selected=False,
                    rows=first.fill.filled_values,
                    fill=first.fill,
                    fill_options=found + rest,
                )
            )
    return lookups + others


# ----- drop_rows_with_missing -----


def drop_suggestion(
    frame: pd.DataFrame, columns: Sequence[DatasetColumn], sales: str | None
) -> SuggestedStep | None:
    """Rows without a date, offered unticked (the user may add other columns)."""
    dates = [
        c.column_name
        for c in columns
        if (_role(c) == "date" or c.inferred_type in DATE_TYPES)
        and bool(frame[c.column_name].isna().any())
    ]
    if not dates:
        return None
    step = DropRowsWithMissing(operation="drop_rows_with_missing", columns=dates[:1])
    kept, effect = missing.drop_rows_with_missing(frame, step, sales)
    if kept.empty:
        return None
    return SuggestedStep(
        step=step, selected=False, rows=effect.rows_removed, drop=effect.drop or DropCounts()
    )
