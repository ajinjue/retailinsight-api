"""Validate, suggest and run cleaning steps on a version's frame, and profile the result.

Steps run in a fixed order whatever order they were sent in:
1. merges (they name the stored spellings), trimming, number conversion and date parsing make
   the values consistent, so the same thing is written the same way;
2. duplicate removal then also catches rows those steps made identical ("2026-03-04" and
   "Mar 04, 2026"), before anything is filled or counted twice;
3. fills come after it, so a lookup sees one spelling per key (before the merges, 75 of the 120
   demo products have several category spellings) and an invented value never makes two
   different rows look identical;
4. dropping rows with missing values comes last, so it removes only rows still empty after the
   fills, and the sales it removes are measured on what would really be removed.
The result is typed and profiled again by app/profiling, exactly like an upload.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

import pandas as pd

from app.errors import InvalidParametersError
from app.ingestion.headers import ColumnNames
from app.ingestion.table import RawTable, SourceInfo
from app.preparation import missing
from app.preparation import steps as ops
from app.preparation import suggest_missing as more
from app.preparation.numbers import CurrencyRule, Outcome, convert_value
from app.preparation.variants import VariantGroup, variant_groups
from app.profiling import ProfiledTable, profile_table
from app.profiling.types import PARTIAL_SHARE
from app.schemas.datasets import DatasetColumn, DatasetProfile, plain_text
from app.schemas.preparation import (
    MAX_FROM_VALUE,
    MAX_MERGES,
    MAX_NAME,
    MAX_STEPS,
    CategoryMerge,
    ConvertToNumeric,
    DropRowsWithMissing,
    FillMissing,
    MergeCategoryVariants,
    MergeSuggestion,
    ParseDates,
    PrepStep,
    RemoveExactDuplicates,
    StepEffect,
    SuggestedStep,
    TrimAndNormaliseText,
    TypeChange,
)

TEXT_TYPES = frozenset({"string", "category"})
ID_REPEAT_SHARE = 0.01
_SAMPLE = 200
# Suggestions never exceed MAX_STEPS: merges take at most MAX_MERGE_STEPS, trim and convert
# one each, the dates what is left before two duplicate steps and the drop, the fills the rest.
RESERVED_AFTER_DATES = 3
MAX_MERGE_STEPS = MAX_STEPS // 2 - 3
_FORMATTED = r"[^0-9.+\-]"  # anything beyond a plain signed number
ORDER = {
    "merge_category_variants": 0,
    "trim_and_normalise_text": 1,
    "convert_to_numeric": 2,
    "parse_dates": 3,
    "remove_exact_duplicates": 4,
    "fill_missing": 5,
    "drop_rows_with_missing": 6,
}
DATE_TYPES = frozenset({"date", "datetime"})
SALES_ROLES = ("revenue", "net_revenue")


def _invalid(detail: str) -> InvalidParametersError:
    return InvalidParametersError(f"Invalid request: check steps ({detail}).")


def _step_columns(step: PrepStep) -> list[str]:
    if isinstance(step, FillMissing):
        return [step.column] + ([step.key_column] if step.key_column else [])
    if isinstance(step, MergeCategoryVariants | ParseDates):
        return [step.column]
    return step.columns or []


def role_of(column: DatasetColumn) -> str | None:
    return column.confirmed_role or column.suggested_role


def sales_column(columns: Sequence[DatasetColumn]) -> str | None:
    """The main sales metric: the revenue column (confirmed, else suggested), else net revenue."""
    for role in SALES_ROLES:
        for confirmed in (True, False):
            for c in columns:
                if (c.confirmed_role if confirmed else c.suggested_role) == role:
                    return c.column_name
    return None


def step_types(steps: Sequence[PrepStep], columns: Sequence[DatasetColumn]) -> dict[str, str]:
    """Column types as the fills of a request see them: converted columns hold numbers and
    parsed columns dates (the earlier steps of the same request run first)."""
    types = {c.column_name: c.inferred_type for c in columns}
    for step in steps:
        if isinstance(step, ConvertToNumeric):
            types.update(dict.fromkeys(step.columns, "decimal"))
        elif isinstance(step, ParseDates):
            types[step.column] = "date"
    return types


def _check_fill(step: FillMissing, types: dict[str, str], roles: dict[str, str | None]) -> None:
    kind, role = types[step.column], roles[step.column]
    if step.method == "lookup":
        if kind not in TEXT_TYPES or role in ("identifier", "date"):
            raise _invalid("lookup fills text columns only, never a date or an identifier")
        return
    if kind in DATE_TYPES or role in ("identifier", "date"):
        raise _invalid("a date or an identifier is never filled with an invented value")
    if step.method in ("median", "zero") and kind not in missing.NUMBER_TYPES:
        raise _invalid("median and zero fill number columns only")
    if step.method == "constant" and (
        kind not in TEXT_TYPES | missing.NUMBER_TYPES
        or missing.constant_value(step.value, kind) is None
    ):
        raise _invalid("the constant does not fit the column")


def validate_steps(
    steps: list[PrepStep], columns: list[DatasetColumn], frame: pd.DataFrame
) -> None:
    """422 for a step that names an unknown column, a column of the wrong type, a merged
    spelling the column does not hold, an invented fill of a date or an identifier, or dates
    whose day/month order the values do not prove and the user did not choose. Messages never
    repeat data values."""
    types = {c.column_name: c.inferred_type for c in columns}
    roles = {c.column_name: role_of(c) for c in columns}
    after = step_types(steps, columns)
    for step in steps:
        names = _step_columns(step)
        if any(name not in types or name not in frame.columns for name in names):
            raise _invalid("a column name is not in this dataset")
        if isinstance(step, RemoveExactDuplicates | DropRowsWithMissing):
            continue
        if isinstance(step, FillMissing):
            _check_fill(step, after, roles)
            continue
        if any(types[name] not in TEXT_TYPES for name in names):
            raise _invalid(f"{step.operation} works on text columns only")
        if isinstance(step, ParseDates):
            missing.date_order(frame[step.column], step.order)  # 422 when it must be chosen
        if isinstance(step, MergeCategoryVariants):
            present = set(frame[step.column].dropna())
            if any(m.from_value not in present for m in step.mapping):
                raise _invalid("a merged spelling is not in the column")


def ordered_steps(steps: list[PrepStep]) -> list[PrepStep]:
    """The steps in the order they run."""
    return sorted(steps, key=lambda s: ORDER[s.operation])


def run_steps(
    frame: pd.DataFrame,
    steps: list[PrepStep],
    rule: CurrencyRule,
    columns: Sequence[DatasetColumn] = (),
) -> tuple[pd.DataFrame, list[StepEffect]]:
    """The cleaned frame (index kept from the input, 0-based rows) and one effect per step.
    columns gives the fills their column types and the drop its sales column."""
    result = frame
    effects: list[StepEffect] = []
    types = step_types(steps, columns)
    for step in ordered_steps(steps):
        if isinstance(step, MergeCategoryVariants):
            result, effect = ops.merge_category_variants(result, step)
        elif isinstance(step, TrimAndNormaliseText):
            result, effect = ops.trim_and_normalise_text(result, step)
        elif isinstance(step, ConvertToNumeric):
            result, effect = ops.convert_to_numeric(result, step, rule)
        elif isinstance(step, ParseDates):
            result, effect = missing.parse_dates(result, step)
        elif isinstance(step, FillMissing):
            kind = types.get(step.column) or _frame_type(result[step.column])
            result, effect = missing.fill_missing(result, step, kind)
        elif isinstance(step, DropRowsWithMissing):
            result, effect = missing.drop_rows_with_missing(result, step, sales_column(columns))
            if result.empty:
                raise _invalid("dropping these rows would leave no rows")
        else:
            result, effect = ops.remove_exact_duplicates(result, step)
        effects.append(effect)
    return result, effects


def _frame_type(values: pd.Series) -> str:
    if pd.api.types.is_integer_dtype(values):
        return "integer"
    if pd.api.types.is_float_dtype(values):
        return "decimal"
    return "string"


def changes_nothing(effects: Sequence[StepEffect]) -> bool:
    return all(e.rows_changed == 0 and e.rows_removed == 0 for e in effects)


def profile_result(frame: pd.DataFrame, base: DatasetProfile) -> ProfiledTable:
    """Type and profile a cleaned frame as the profiler does an upload; headers and source
    details stay those of the base version."""
    renamed_names = {w.column for w in base.warnings if w.code == "renamed_columns"}
    names = [c.name for c in base.columns]
    column_names = ColumnNames(
        names=names,
        source_names=[c.source_name for c in base.columns],
        renamed=[i for i, name in enumerate(names) if name in renamed_names],
    )
    source = SourceInfo(base.source.file_type, base.source.encoding, base.source.delimiter)
    raw = frame[names].reset_index(drop=True)
    return profile_table(RawTable(raw, column_names, source))


def type_changes(before: DatasetProfile, after: DatasetProfile) -> list[TypeChange]:
    old = {c.name: c.inferred_type for c in before.columns}
    return [
        TypeChange(column=c.name, before=old[c.name], after=c.inferred_type)
        for c in after.columns
        if old.get(c.name, c.inferred_type) != c.inferred_type
    ]


# ----- suggestions -----


def _group_merges(group: VariantGroup, counts: Counter[str]) -> list[MergeSuggestion]:
    """The merges of one group into its most frequent spelling, cleaned of edge spaces and
    invisible characters (so the canonical spelling itself may be merged too). Spellings
    longer than a request allows are left out."""
    target = plain_text(group.canonical)
    if target is None or len(target) > MAX_NAME:
        return []
    return [
        MergeSuggestion(from_value=v, to_value=target, rows=counts[v])
        for v in (group.canonical, *group.variants)
        if v != target and len(v) <= MAX_FROM_VALUE
    ]


def _merge_suggestions(
    frame: pd.DataFrame, text_columns: list[str], categories: set[str]
) -> list[SuggestedStep]:
    found: list[SuggestedStep] = []
    total = 0
    for column in text_columns:
        if column not in categories or len(found) == MAX_MERGE_STEPS:
            continue
        counts = Counter({str(k): int(n) for k, n in frame[column].value_counts().items()})
        merges = [m for group in variant_groups(counts) for m in _group_merges(group, counts)]
        targets = {m.to_value for m in merges}
        merges = [m for m in merges if m.from_value not in targets][: MAX_MERGES - total]
        total += len(merges)
        if merges:
            step = MergeCategoryVariants(
                operation="merge_category_variants",
                column=column,
                mapping=[
                    CategoryMerge(from_value=m.from_value, to_value=m.to_value) for m in merges
                ],
            )
            found.append(
                SuggestedStep(
                    step=step, selected=True, rows=sum(m.rows for m in merges), merges=merges
                )
            )
    return found


def _trim_suggestion(frame: pd.DataFrame, text_columns: list[str]) -> SuggestedStep | None:
    changing = [
        c
        for c in text_columns
        if any(" ".join(str(v).split()) != v for v in frame[c].dropna().unique())
    ]
    if not changing:
        return None
    step = TrimAndNormaliseText(operation="trim_and_normalise_text", columns=changing)
    _, effect = ops.trim_and_normalise_text(frame, step)
    return SuggestedStep(step=step, selected=True, rows=effect.rows_changed)


def _looks_numeric(values: pd.Series, rule: CurrencyRule) -> bool:
    """Most values convert, and some carry a currency mark, separator or bracket (so a column
    of plain digit codes such as "00123" is not offered)."""
    present = values.dropna().astype(str)
    if present.empty:
        return False
    sample = present.head(_SAMPLE)
    if float(sample.map(lambda v: convert_value(v, rule).outcome == Outcome.CONVERTED).mean()) < (
        PARTIAL_SHARE
    ):
        return False  # a cheap first look, as the profiler's date check
    distinct = {v: convert_value(v, rule).outcome for v in present.unique()}
    outcomes = present.map(distinct)
    converted = outcomes == Outcome.CONVERTED
    if float(converted.mean()) < PARTIAL_SHARE:
        return False
    return bool(present[converted].str.contains(_FORMATTED).any())


def _convert_suggestion(
    frame: pd.DataFrame,
    text_columns: list[str],
    profile: DatasetProfile,
    columns: list[DatasetColumn],
    rule: CurrencyRule,
) -> SuggestedStep | None:
    flagged = {
        w.column for w in profile.warnings if w.suggestion == "convert_to_numeric" and w.column
    }
    identifiers = {
        c.column_name for c in columns if (c.confirmed_role or c.suggested_role) == "identifier"
    }
    chosen = [
        c
        for c in text_columns
        if c not in identifiers and (c in flagged or _looks_numeric(frame[c], rule))
    ]
    if not chosen:
        return None
    step = ConvertToNumeric(operation="convert_to_numeric", columns=chosen)
    _, effect = ops.convert_to_numeric(frame, step, rule)
    return SuggestedStep(
        step=step,
        selected=True,
        rows=effect.rows_changed,
        failed_values=effect.failed_values,
        other_currency=effect.other_currency,
    )


def _duplicate_suggestions(
    cleaned: pd.DataFrame, columns: list[DatasetColumn]
) -> list[SuggestedStep]:
    found = []
    exact = int(cleaned.duplicated().sum())
    if exact:
        step = RemoveExactDuplicates(operation="remove_exact_duplicates")
        found.append(SuggestedStep(step=step, selected=True, rows=exact))
    distinct = cleaned.drop_duplicates()
    # One choice by identifier at most: a request takes one duplicate step (the website makes
    # it and the full-row step alternatives).
    for c in columns:
        if (c.confirmed_role or c.suggested_role) != "identifier":
            continue
        values = distinct[c.column_name]
        repeats = int((values.notna() & values.duplicated()).sum())
        # Only a column that is meant to be unique (a transaction id, not a product id that
        # many rows share): repeats in at most ID_REPEAT_SHARE of its values.
        if 0 < repeats <= ID_REPEAT_SHARE * int(values.notna().sum()):
            step = RemoveExactDuplicates(
                operation="remove_exact_duplicates", columns=[c.column_name]
            )
            found.append(SuggestedStep(step=step, selected=False, rows=exact + repeats))
            break
    return found


def suggest_steps(
    frame: pd.DataFrame,
    profile: DatasetProfile,
    columns: list[DatasetColumn],
    rule: CurrencyRule,
) -> list[SuggestedStep]:
    """The steps the data calls for, in the order they run. Each is measured on the frame the
    earlier suggested (ticked) steps leave, as applying them all would find it: duplicates
    after the merges, trim, conversion and dates; fills after the duplicates; the drop after
    the fills. At most MAX_STEPS, so the list can always be sent back."""
    text_columns = [c.column_name for c in columns if c.inferred_type in TEXT_TYPES]
    categories = {c.column_name for c in columns if c.inferred_type == "category"}
    suggested = _merge_suggestions(frame, text_columns, categories)
    merged, _ = run_steps(frame, [s.step for s in suggested], rule)
    trim = _trim_suggestion(merged, text_columns)  # what the merges leave to trim
    convert = _convert_suggestion(frame, text_columns, profile, columns, rule)
    suggested += [s for s in (trim, convert) if s is not None]
    cleaned, _ = run_steps(frame, [s.step for s in suggested], rule)
    # Room for the dates: two duplicate steps and the drop come after them.
    dates_room = MAX_STEPS - len(suggested) - RESERVED_AFTER_DATES
    suggested += more.parse_suggestions(cleaned, profile, columns)[: max(dates_room, 0)]
    parsed, _ = run_steps(frame, _ticked(suggested), rule, columns)
    suggested += _duplicate_suggestions(parsed, columns)
    deduplicated, _ = run_steps(frame, _ticked(suggested), rule, columns)
    room = MAX_STEPS - len(suggested) - 1  # one left for the drop
    types = step_types(_ticked(suggested), columns)
    fills = more.fill_suggestions(deduplicated, columns, types)[: max(room, 0)]
    suggested += fills
    filled, _ = run_steps(frame, _ticked(suggested), rule, columns)
    drop = more.drop_suggestion(filled, columns, sales_column(columns))
    return suggested + ([drop] if drop is not None else [])


def _ticked(suggested: list[SuggestedStep]) -> list[PrepStep]:
    return [s.step for s in suggested if s.selected]
