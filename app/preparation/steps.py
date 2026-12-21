"""The cleaning operations (PRD 10.8): pure functions from a frame to a new frame and an effect.

None of them changes its input. Text columns hold str or None (as the profiler stores them);
each operation writes text, and the result is typed again by the profiler (app/preparation/
runner.py), so a converted column gets the type an uploaded column of plain numbers would.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from app.preparation.numbers import CurrencyRule, Outcome, convert_value
from app.profiling.jsonsafe import to_json_value
from app.schemas.preparation import (
    ConvertToNumeric,
    ExampleRow,
    MergeCategoryVariants,
    RemoveExactDuplicates,
    StepEffect,
    TrimAndNormaliseText,
)

MAX_EXAMPLES = 5
EXAMPLE_MAX_TEXT = 1_000  # characters per example text cell, as GET /preview


@dataclass
class _Changes:
    """Which cells of which rows a step changed, and which of them failed."""

    columns: list[str]
    before: pd.DataFrame
    changed: pd.DataFrame  # bool, same shape as before
    failed: pd.Series = field(default_factory=lambda: pd.Series(dtype=bool))  # rows
    failed_values: int = 0
    other_currency: int = 0


def _cell(value: Any) -> Any:
    return to_json_value(value, max_text=EXAMPLE_MAX_TEXT)


def _row_number(label: Hashable) -> int:
    return int(str(label)) + 1


def _examples(changes: _Changes, after: pd.DataFrame) -> list[ExampleRow]:
    rows = changes.changed.any(axis=1)
    failed = changes.failed.reindex(rows.index, fill_value=False) & rows
    ordered = [*rows.index[failed], *rows.index[rows & ~failed]][:MAX_EXAMPLES]
    return [
        ExampleRow(
            row_number=_row_number(label),
            before=[_cell(changes.before.at[label, c]) for c in changes.columns],
            after=[_cell(after.at[label, c]) for c in changes.columns],
        )
        for label in ordered
    ]


def _effect(operation: Any, changes: _Changes, after: pd.DataFrame) -> StepEffect:
    changed = changes.changed
    return StepEffect(
        operation=operation,
        columns=changes.columns,
        rows_changed=int(changed.any(axis=1).sum()),
        cells_changed=int(changed.to_numpy().sum()),
        failed_values=changes.failed_values,
        other_currency=changes.other_currency,
        example_columns=changes.columns,
        examples=_examples(changes, after),
    )


def _per_value(values: pd.Series, function: Callable[[str], Any]) -> pd.Series:
    """function applied once per distinct present value (columns repeat values a lot);
    missing cells stay None."""
    present = values.dropna()
    results = {v: function(str(v)) for v in present.unique()}
    mapped = present.map(results)
    return pd.Series(mapped, index=values.index, dtype=object).where(values.notna(), None)


def _differs(before: pd.Series, after: pd.Series) -> pd.Series:
    both_missing = before.isna() & after.isna()
    return ~both_missing & (before.isna() | after.isna() | (before != after))


def merge_category_variants(
    frame: pd.DataFrame, step: MergeCategoryVariants
) -> tuple[pd.DataFrame, StepEffect]:
    mapping = {m.from_value: m.to_value for m in step.mapping}
    before = frame[step.column]
    after = _per_value(before, lambda v: mapping.get(v, v))
    result = frame.assign(**{step.column: after})
    changes = _Changes(
        [step.column], frame[[step.column]], pd.DataFrame({step.column: _differs(before, after)})
    )
    return result, _effect(step.operation, changes, result)


def _normalise(value: str, case: str) -> str:
    text = " ".join(value.split())
    if case == "lower":
        return text.lower()
    if case == "upper":
        return text.upper()
    if case == "title":
        return text.title()
    return text


def trim_and_normalise_text(
    frame: pd.DataFrame, step: TrimAndNormaliseText
) -> tuple[pd.DataFrame, StepEffect]:
    updates: dict[str, pd.Series] = {}
    changed: dict[str, pd.Series] = {}
    for column in step.columns:
        before = frame[column]
        updates[column] = _per_value(before, lambda v: _normalise(v, step.case))
        changed[column] = _differs(before, updates[column])
    result = frame.assign(**updates)
    changes = _Changes(step.columns, frame[step.columns], pd.DataFrame(changed))
    return result, _effect(step.operation, changes, result)


def convert_to_numeric(
    frame: pd.DataFrame, step: ConvertToNumeric, rule: CurrencyRule
) -> tuple[pd.DataFrame, StepEffect]:
    updates: dict[str, pd.Series] = {}
    changed: dict[str, pd.Series] = {}
    failed_rows = pd.Series(False, index=frame.index)
    failed_values = other_currency = 0
    for column in step.columns:
        before = frame[column]
        results = _per_value(before, lambda v: convert_value(v, rule))
        outcomes = results.map(lambda r: r.outcome, na_action="ignore")
        failed = outcomes.isin((Outcome.FAILED, Outcome.OTHER_CURRENCY))
        failed_rows |= failed
        failed_values += int(failed.sum())
        other_currency += int((outcomes == Outcome.OTHER_CURRENCY).sum())
        after = results.map(lambda r: r.text, na_action="ignore").astype(object)
        updates[column] = after.where(after.notna(), None)
        changed[column] = _differs(before, updates[column])
    result = frame.assign(**updates)
    changes = _Changes(
        step.columns,
        frame[step.columns],
        pd.DataFrame(changed),
        failed_rows,
        failed_values,
        other_currency,
    )
    return result, _effect(step.operation, changes, result)


def remove_exact_duplicates(
    frame: pd.DataFrame, step: RemoveExactDuplicates
) -> tuple[pd.DataFrame, StepEffect]:
    subset = step.columns or list(frame.columns)
    keys = frame[subset]
    duplicated = keys.duplicated(keep="first")  # missing values count as equal
    if step.columns:  # by selected columns: an unknown id is not a repeated one
        duplicated &= keys.notna().all(axis=1)
    result = frame[~duplicated]
    removed = frame.index[duplicated]
    examples = []
    if len(removed):
        first_of = keys.groupby(list(keys.columns), dropna=False, sort=False).ngroup()
        firsts = first_of[~duplicated]
        first_label = pd.Series(firsts.index, index=firsts.to_numpy())
        for label in removed[:MAX_EXAMPLES]:
            examples.append(
                ExampleRow(
                    row_number=_row_number(label),
                    before=[_cell(frame.at[label, c]) for c in frame.columns],
                    after=None,
                    duplicate_of=_row_number(first_label[first_of[label]]),
                )
            )
    effect = StepEffect(
        operation=step.operation,
        columns=subset,
        rows_changed=len(removed),
        cells_changed=0,
        rows_removed=len(removed),
        example_columns=list(frame.columns),
        examples=examples,
    )
    return result, effect
