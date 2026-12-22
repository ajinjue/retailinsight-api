"""Missing values and dates (PRD 10.8): fill_missing, drop_rows_with_missing, parse_dates.

Pure functions from a frame to a new frame and an effect, like app/preparation/steps.py. A
lookup fill takes a value only from what the data states: a key (a product id) whose rows
with a value all agree, and at least two of them do. Every other fill method invents values,
and the effect counts them. A parse never guesses a day/month order: the caller passes the
order the user chose or the values prove.
"""

from __future__ import annotations

import math
import numbers
import re
from dataclasses import dataclass
from datetime import datetime, time
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

import pandas as pd

from app.errors import InvalidParametersError
from app.preparation.steps import MAX_EXAMPLES, _cell, _Changes, _effect, _row_number
from app.profiling.types import DAY_FIRST, MONTH_FIRST, slash_evidence
from app.profiling.types import parse_dates as parse_date_values
from app.schemas.preparation import (
    DropCounts,
    DropRowsWithMissing,
    ExampleRow,
    FillCounts,
    FillMissing,
    ParseDates,
    StepEffect,
)

NUMBER_TYPES = frozenset({"integer", "decimal"})
ORDER_FORMAT = {"day_first": DAY_FIRST, "month_first": MONTH_FIRST}
MIN_AGREEING_ROWS = 2  # a lookup key needs at least this many rows with the same value


@dataclass(frozen=True)
class Lookup:
    """What a lookup from key_column would do to column's empty cells."""

    values: pd.Series  # the value for each empty row that can be filled (index: rows)
    several_values: int  # empty cells whose key has several values
    single_row: int  # empty cells whose key has only one row with a value
    no_value: int  # empty cells with no key, or a key with no row holding a value


def lookup(frame: pd.DataFrame, column: str, key_column: str) -> Lookup:
    target, key = frame[column], frame[key_column]
    empty = target.isna()
    known = ~empty & key.notna()
    groups = target[known].groupby(key[known], sort=False)
    distinct, rows = groups.nunique(), groups.size()
    usable = distinct[(distinct == 1) & (rows >= MIN_AGREEING_ROWS)].index
    first = groups.first()
    wanted = key[empty]
    keyed = wanted.notna()
    fill = wanted[keyed & wanted.isin(usable)]
    several = keyed & wanted.isin(distinct[distinct > 1].index)
    single = keyed & wanted.isin(rows[(rows == 1) & (distinct == 1)].index)
    return Lookup(
        values=fill.map(first),
        several_values=int(several.sum()),
        single_row=int(single.sum()),
        no_value=int(len(wanted) - len(fill) - several.sum() - single.sum()),
    )


def _whole(value: float) -> int:
    return int(Decimal(repr(value)).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


_INTEGER = re.compile(r"[+-]?[0-9]{1,15}")
_DECIMAL = re.compile(r"[+-]?(?:[0-9]{1,15}(?:\.[0-9]*)?|\.[0-9]+)")


def constant_value(value: str | None, inferred_type: str) -> Any:
    """A constant as the column holds it: text as given (already cleaned), a whole number for
    an integer column, a number for a decimal one; None when it does not fit."""
    if value is None:
        return None
    if inferred_type == "integer":
        return int(value) if _INTEGER.fullmatch(value) else None
    if inferred_type == "decimal":
        return float(value) if _DECIMAL.fullmatch(value) else None
    return value


def invented_value(values: pd.Series, method: str, inferred_type: str, constant: Any) -> Any:
    """The value a median, mode, zero or constant fill writes (None: nothing to fill with)."""
    present = values.dropna()
    if inferred_type in NUMBER_TYPES:
        present = pd.to_numeric(present)  # text numbers of a column converted just before
    if method == "constant":
        return constant
    if method == "zero":
        return 0 if inferred_type == "integer" else 0.0
    if present.empty:
        return None
    if method == "median":
        median = float(pd.to_numeric(present).median())
        return _whole(median) if inferred_type == "integer" else median
    counts = present.value_counts()
    tied = counts[counts == counts.max()].index
    return sorted(tied, key=_order)[0]  # mode: a tie goes to the first in sort order


def _order(value: Any) -> tuple[int, float, str]:
    """Numbers by value (9 before 10), then text by its spelling."""
    if isinstance(value, numbers.Real):  # booleans too: False before True
        return (0, float(value), "")
    return (1, 0.0, str(value))


def _text_number_kind(values: pd.Series) -> str:
    """A text column of numbers (just converted in the same request): integer when every
    present value is a whole number, as the profiler will type it."""
    present = values.dropna().astype(str)
    return "integer" if bool(present.str.fullmatch(_INTEGER.pattern).all()) else "decimal"


def _as_number_text(value: Any, step: FillMissing) -> Any:
    """The fill value as a converted column holds numbers: plain text ("0", "1.5")."""
    if step.method == "constant" or isinstance(value, str):
        return step.value if step.method == "constant" else value
    return str(int(value)) if isinstance(value, numbers.Integral) else repr(float(value))


def fill_missing(
    frame: pd.DataFrame, step: FillMissing, inferred_type: str
) -> tuple[pd.DataFrame, StepEffect]:
    before = frame[step.column]
    empty = before.isna()
    counts = FillCounts()
    if step.method == "lookup" and step.key_column is not None:
        found = lookup(frame, step.column, step.key_column)
        fill = found.values
        counts = FillCounts(
            several_values=found.several_values,
            single_row=found.single_row,
            no_value=found.no_value,
        )
    else:
        # A column converted earlier in the same request still holds text numbers: its fill is
        # worked out as the profiler will type it and written as text too.
        number_text = before.dtype == object and inferred_type in NUMBER_TYPES
        kind = _text_number_kind(before) if number_text else inferred_type
        constant = constant_value(step.value, inferred_type)
        value = invented_value(before, step.method, kind, constant)
        written = _as_number_text(value, step) if number_text and value is not None else value
        fill = pd.Series(written, index=before.index[empty], dtype=object)
        if value is None:
            fill = fill.iloc[:0]
        counts = counts.model_copy(
            update={"invented_values": len(fill), "fill_value": _cell(value)}
        )
    after = before.copy()
    if len(fill):
        if after.dtype == object:
            after.loc[fill.index] = fill.to_numpy(dtype=object)
        else:
            after = after.astype(object)
            after.loc[fill.index] = fill.to_numpy(dtype=object)
            after = after.astype(before.dtype)
    filled = pd.Series(False, index=before.index)
    filled.loc[fill.index] = True
    counts = counts.model_copy(update={"filled_values": len(fill)})
    result = frame.assign(**{step.column: after})
    shown = [step.column] + ([step.key_column] if step.key_column else [])
    changed = pd.DataFrame({c: filled if c == step.column else False for c in shown})
    effect = _effect(step.operation, _Changes(shown, frame[shown], changed), result)
    return result, effect.model_copy(update={"fill": counts})


def _sum(values: pd.Series) -> float | None:
    if not pd.api.types.is_numeric_dtype(values) or pd.api.types.is_bool_dtype(values):
        return None
    total = float(values.sum())
    return total if math.isfinite(total) else None


def drop_rows_with_missing(
    frame: pd.DataFrame, step: DropRowsWithMissing, sales_column: str | None
) -> tuple[pd.DataFrame, StepEffect]:
    empty = frame[step.columns].isna().any(axis=1)
    result = frame[~empty]
    removed = frame.index[empty]
    examples = [
        ExampleRow(
            row_number=_row_number(label),
            before=[_cell(frame.at[label, c]) for c in frame.columns],
            after=None,
        )
        for label in removed[:MAX_EXAMPLES]
    ]
    drop = DropCounts()
    if sales_column is not None and sales_column in frame.columns:
        total, lost = _sum(frame[sales_column]), _sum(frame.loc[empty, sales_column])
        if total is not None and lost is not None:
            drop = DropCounts(sales_column=sales_column, sales_removed=lost, sales_total=total)
    effect = StepEffect(
        operation=step.operation,
        columns=step.columns,
        rows_changed=len(removed),
        cells_changed=0,
        rows_removed=len(removed),
        example_columns=list(frame.columns),
        examples=examples,
        drop=drop,
    )
    return result, effect


def _iso(value: pd.Timestamp, with_time: bool) -> str:
    stamp: datetime = value.to_pydatetime()
    if not with_time:
        return stamp.date().isoformat()
    return stamp.isoformat(sep=" ")


def date_order(values: pd.Series, chosen: str | None) -> str | None:
    """The d/m order to read with: the user's choice, else the one the values prove; None when
    no value is d/m-shaped. Never a guess: an unproven order without a choice is refused."""
    if chosen:
        return ORDER_FORMAT[chosen]
    evidence = slash_evidence(values.dropna().astype(str).str.strip())
    if evidence.proven:
        return evidence.proven
    if evidence.either_order:
        return DAY_FIRST  # 01/01/2026: both orders read the same
    if evidence.needs_choice:
        raise InvalidParametersError(
            "Invalid request: check steps (choose the day/month order for parse_dates)."
        )
    return None


def read_dates(values: pd.Series, chosen: str | None) -> pd.Series:
    """Text dates as ISO text (dates, or date and time when any value has a time); values that
    cannot be read are None. chosen is "day_first", "month_first" or None."""
    present = values.dropna().astype(str).str.strip()
    parsed, _ = parse_date_values(present, None, date_order(present, chosen))
    hits = parsed.dropna()
    with_time = bool((hits.dt.time != time(0, 0)).any()) if len(hits) else False
    text = hits.map(lambda v: _iso(v, with_time))
    out = pd.Series(None, index=values.index, dtype=object)
    out.loc[text.index] = text.to_numpy(dtype=object)
    return out


def parse_dates(frame: pd.DataFrame, step: ParseDates) -> tuple[pd.DataFrame, StepEffect]:
    before = frame[step.column]
    after = read_dates(before, step.order)
    failed = before.notna() & after.isna()
    changed = failed | (before.notna() & after.notna() & (before.astype(str) != after))
    result = frame.assign(**{step.column: after})
    changes = _Changes(
        [step.column],
        frame[[step.column]],
        pd.DataFrame({step.column: changed}),
        failed,
        int(failed.sum()),
    )
    return result, _effect(step.operation, changes, result)
