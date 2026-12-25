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
5. enrichment steps (add_date_parts, then add_calendar_features) come after every cleaning
   step, so derived values are read from the cleaned dates; earlier derived columns are then
   re-derived from their stored derivation (app/preparation/enrich/registry.py), so a Clean
   never leaves them stale. Cleaning steps may not name a derived column.
The result is typed and profiled again by app/profiling, exactly like an upload (derived
columns keep their fixed types and get no quality warnings).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from app.errors import InvalidParametersError
from app.ingestion.headers import ColumnNames
from app.ingestion.table import RawTable, SourceInfo
from app.preparation import missing
from app.preparation import steps as ops
from app.preparation import suggest_missing as more
from app.preparation.enrich import measures, suggest
from app.preparation.enrich import registry as enrich
from app.preparation.enrich.texts import counted, text
from app.preparation.numbers import CurrencyRule, Outcome, convert_value
from app.preparation.variants import VariantGroup, variant_groups
from app.profiling import ProfiledTable, profile_table
from app.profiling.types import PARTIAL_SHARE
from app.schemas.datasets import ColumnRole, DatasetColumn, DatasetProfile, plain_text
from app.schemas.preparation import (
    ENRICH_OPERATIONS,
    ENRICH_STEPS,
    MAX_FROM_VALUE,
    MAX_MERGES,
    MAX_NAME,
    MAX_STEPS,
    AddCalendarFeatures,
    AddDateParts,
    AddGrossMargin,
    AddNetSales,
    AddUnitPrice,
    AddValueBands,
    CategoryMerge,
    ConvertToNumeric,
    DerivedRefresh,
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
_ONE_COLUMN = (MergeCategoryVariants, ParseDates, AddDateParts, AddCalendarFeatures, AddValueBands)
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
    "add_date_parts": 7,
    "add_calendar_features": 8,
    "add_net_sales": 9,
    "add_unit_price": 10,
    "add_gross_margin": 11,
    "add_value_bands": 12,
}
DATE_TYPES = frozenset({"date", "datetime"})
SALES_ROLES = ("revenue", "net_revenue")


def _invalid(detail: str) -> InvalidParametersError:
    return InvalidParametersError(f"Invalid request: check steps ({detail}).")


def _step_columns(step: PrepStep) -> list[str]:
    if isinstance(step, FillMissing):
        return [step.column] + ([step.key_column] if step.key_column else [])
    if isinstance(step, AddNetSales):
        return [step.column] + ([step.discount_column] if step.discount_column else [])
    if isinstance(step, AddGrossMargin | AddUnitPrice):
        second = step.cost_column if isinstance(step, AddGrossMargin) else step.quantity_column
        return [step.column, second]
    if isinstance(step, _ONE_COLUMN):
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


def _check_enrich(
    steps: Sequence[PrepStep],
    columns: list[DatasetColumn],
    frame: pd.DataFrame,
    settings: enrich.EnrichSettings | None,
) -> None:
    """Enrichment steps: the date column, the business place and the column caps, checked
    before anything runs (so a preparation never fails halfway)."""
    chosen = [s for s in ordered_steps(list(steps)) if isinstance(s, ENRICH_STEPS)]
    if not chosen:
        return
    if settings is None:  # pragma: no cover - the routes always pass the settings
        raise _invalid("enrichment needs the business settings")
    dated = _parsed_columns(steps, columns)
    # A date column parse_dates reads in the same request is checked as that step reads it
    # (its chosen day/month order), never by pandas' own guess.
    named = {s.column for s in chosen}
    read = {
        s.column: missing.read_dates(frame[s.column], s.order)
        for s in steps
        if isinstance(s, ParseDates) and s.column in named
    }
    checked = frame.assign(**read) if read else frame
    for step in chosen:
        problem = enrich.step_problem(step, dated, checked, settings, _planned(chosen))
        if problem is not None:
            raise enrich.EnrichRefusedError(problem)
        missing_choice = enrich.missing_choice(step, settings.locale)
        if missing_choice is not None:
            raise InvalidParametersError(missing_choice)
    _check_clean_first(steps, chosen, columns, settings.locale)
    added = enrich.new_column_count(chosen, columns, settings)
    problem = enrich.size_problem(len(frame), len(frame.columns) + added, settings)
    if problem is not None:
        raise enrich.EnrichRefusedError(problem)


def _check_clean_first(
    steps: Sequence[PrepStep],
    chosen: Sequence[PrepStep],
    columns: Sequence[DatasetColumn],
    locale: str,
) -> None:
    """With cleaning steps in the same request, an Enrich step may not read a column an earlier
    Enrich derived (net sales under a margin, a band of a margin): Clean re-derives it only
    after the Enrich steps run, so the new column would be built from old values (security
    review of feat/enrich-money, M2). 422: apply Clean first."""
    if not any(s.operation not in ENRICH_OPERATIONS for s in steps):
        return
    derived = enrich.derived_names(columns)
    net_in_request = any(isinstance(s, AddNetSales) for s in chosen)
    read: list[str] = []
    for step in chosen:
        if isinstance(step, AddValueBands) and step.column in derived:
            read.append(step.column)
        if isinstance(step, AddGrossMargin) and step.basis == "net_sales" and not net_in_request:
            net = measures.net_sales_column(step.column, columns, {})
            read += [net] if net is not None else []
    if read:
        raise InvalidParametersError(text("clean_first", locale, columns=", ".join(read)))


def _planned(chosen: Sequence[PrepStep]) -> dict[str, dict[str, Any]]:
    """The net sales the enrichment steps of a request will add (by a placeholder name), so a
    margin on net sales of the same request is checked as it will run."""
    return {
        f"(net sales of {s.column})": {"operation": "add_net_sales", "source": s.column}
        for s in chosen
        if isinstance(s, AddNetSales) and s.definition is not None
    }


def _parsed_columns(
    steps: Sequence[PrepStep], columns: Sequence[DatasetColumn]
) -> list[DatasetColumn]:
    """The columns as the enrichment steps of a request see them: a column parse_dates reads
    in the same request is a date column, and the date column when an enrichment step of the
    same request names it (the user chose it twice; its text role could not be confirmed as
    a date before)."""
    parsed = {s.column for s in steps if isinstance(s, ParseDates)}
    named = {s.column for s in steps if isinstance(s, AddDateParts | AddCalendarFeatures)}
    return [
        c.model_copy(
            update={"inferred_type": "date"}
            | ({"confirmed_role": "date"} if c.column_name in named else {})
        )
        if c.column_name in parsed
        else c
        for c in columns
    ]


def _check_clean(
    step: PrepStep,
    types: dict[str, str],
    roles: dict[str, str | None],
    after: dict[str, str],
    frame: pd.DataFrame,
) -> None:
    names = _step_columns(step)
    if isinstance(step, RemoveExactDuplicates | DropRowsWithMissing):
        return
    if isinstance(step, FillMissing):
        _check_fill(step, after, roles)
        return
    if any(types[name] not in TEXT_TYPES for name in names):
        raise _invalid(f"{step.operation} works on text columns only")
    if isinstance(step, ParseDates):
        missing.date_order(frame[step.column], step.order)  # 422 when it must be chosen
    if isinstance(step, MergeCategoryVariants):
        present = set(frame[step.column].dropna())
        if any(m.from_value not in present for m in step.mapping):
            raise _invalid("a merged spelling is not in the column")


def validate_steps(
    steps: list[PrepStep],
    columns: list[DatasetColumn],
    frame: pd.DataFrame,
    settings: enrich.EnrichSettings | None = None,
) -> None:
    """422 for a step that names an unknown column, a column of the wrong type, a merged
    spelling the column does not hold, an invented fill of a date or an identifier, dates
    whose day/month order the values do not prove and the user did not choose, a cleaning step
    on a derived column, or an enrichment step that cannot run (no date column, the business
    country missing or not recognised, more columns or cells than an upload may have).
    Messages never repeat data values."""
    types = {c.column_name: c.inferred_type for c in columns}
    roles = {c.column_name: role_of(c) for c in columns}
    derived = enrich.derived_names(columns)
    locale = settings.locale if settings is not None else "en-CA"
    after = step_types(steps, columns)
    for step in steps:
        names = _step_columns(step)
        if any(name not in types or name not in frame.columns for name in names):
            raise _invalid("a column name is not in this dataset")
        if step.operation in ENRICH_OPERATIONS:
            continue
        if set(names) & derived:
            hit = [n for n in names if n in derived]
            raise InvalidParametersError(
                counted("derived_step", len(hit), locale, columns=", ".join(hit))
            )
        _check_clean(step, types, roles, after, frame)
    _check_enrich(steps, columns, frame, settings)


def ordered_steps(steps: list[PrepStep]) -> list[PrepStep]:
    """The steps in the order they run."""
    return sorted(steps, key=lambda s: ORDER[s.operation])


@dataclass
class Prepared:
    """A request's result: the frame, one effect per step, the derivation of every derived
    column of the frame and what re-deriving the earlier ones did."""

    frame: pd.DataFrame
    effects: list[StepEffect]
    derivations: dict[str, dict[str, Any]]
    refreshed: DerivedRefresh | None = None
    before: Mapping[str, Any] | None = None  # the earlier derivations, by column name

    def derived_types(self) -> dict[str, str]:
        return {name: enrich.output_type(d) for name, d in self.derivations.items()}

    def derived_roles(self) -> dict[str, ColumnRole]:
        """Each derived column's role, set by its step (PRD 10.8)."""
        return {name: enrich.output_role(d) for name, d in self.derivations.items()}

    def changes_nothing(self) -> bool:
        """No row changed or removed, no column added or removed, and every derivation as
        it was (a newer holidays version is a change worth a version)."""
        if not changes_nothing(self.effects):
            return False
        if any(a for e in self.effects for a in e.added_columns if not a.replaces):
            return False
        refreshed = self.refreshed
        if refreshed is not None and (refreshed.removed or refreshed.rows_changed):
            return False
        return dict(self.before or {}) == self.derivations


def run_steps(
    frame: pd.DataFrame,
    steps: list[PrepStep],
    rule: CurrencyRule,
    columns: Sequence[DatasetColumn] = (),
    settings: enrich.EnrichSettings | None = None,
) -> tuple[pd.DataFrame, list[StepEffect]]:
    """The cleaned frame (index kept from the input, 0-based rows) and one effect per step.
    columns gives the fills their column types and the drop its sales column."""
    prepared = prepare(frame, steps, rule, columns, settings, refresh=False)
    return prepared.frame, prepared.effects


def prepare(
    frame: pd.DataFrame,
    steps: list[PrepStep],
    rule: CurrencyRule,
    columns: Sequence[DatasetColumn] = (),
    settings: enrich.EnrichSettings | None = None,
    *,
    refresh: bool = True,
) -> Prepared:
    """run_steps, then (refresh) the earlier derived columns re-derived from their stored
    derivation, with every derived column's derivation for the new version."""
    result = frame
    effects: list[StepEffect] = []
    types = step_types(steps, columns)
    dated = _parsed_columns(steps, columns)
    derivations: dict[str, dict[str, Any]] = {}
    for step in ordered_steps(steps):
        if isinstance(step, ENRICH_STEPS):
            assert settings is not None  # noqa: S101 - validate_steps refuses it without
            run = enrich.run_step(result, step, dated, settings, derivations)
            result, effect = run.frame, run.effect
            derivations.update(run.derivations)
            effects.append(effect)
            continue
        result, effect = _clean_step(result, step, rule, types, columns)
        effects.append(effect)
    before = {c.column_name: c.derivation for c in columns if enrich.is_derived(c)}
    if not refresh:
        return Prepared(result, effects, derivations, None, before)
    locale = settings.locale if settings is not None else "en-CA"
    currency = settings.currency if settings is not None else None
    refreshed = enrich.refresh(result, columns, frozenset(derivations), locale, currency)
    replaced_by_steps = {a.name for e in effects for a in e.added_columns}
    kept = {
        name: d
        for name, d in {**before, **refreshed.derivations}.items()
        if name in refreshed.frame.columns and name not in replaced_by_steps and d is not None
    }
    return Prepared(
        refreshed.frame,
        effects,
        {**kept, **derivations},
        refreshed.report,
        before,
    )


def _clean_step(
    frame: pd.DataFrame,
    step: PrepStep,
    rule: CurrencyRule,
    types: dict[str, str],
    columns: Sequence[DatasetColumn],
) -> tuple[pd.DataFrame, StepEffect]:
    if isinstance(step, MergeCategoryVariants):
        result, effect = ops.merge_category_variants(frame, step)
    elif isinstance(step, TrimAndNormaliseText):
        result, effect = ops.trim_and_normalise_text(frame, step)
    elif isinstance(step, ConvertToNumeric):
        result, effect = ops.convert_to_numeric(frame, step, rule)
    elif isinstance(step, ParseDates):
        result, effect = missing.parse_dates(frame, step)
    elif isinstance(step, FillMissing):
        kind = types.get(step.column) or _frame_type(frame[step.column])
        result, effect = missing.fill_missing(frame, step, kind)
    elif isinstance(step, DropRowsWithMissing):
        result, effect = missing.drop_rows_with_missing(frame, step, sales_column(columns))
        if result.empty:
            raise _invalid("dropping these rows would leave no rows")
    else:
        assert isinstance(step, RemoveExactDuplicates)  # noqa: S101 - the last cleaning step
        result, effect = ops.remove_exact_duplicates(frame, step)
    return result, effect


def _frame_type(values: pd.Series) -> str:
    if pd.api.types.is_integer_dtype(values):
        return "integer"
    if pd.api.types.is_float_dtype(values):
        return "decimal"
    return "string"


def changes_nothing(effects: Sequence[StepEffect]) -> bool:
    return all(e.rows_changed == 0 and e.rows_removed == 0 for e in effects)


def profile_result(
    frame: pd.DataFrame, base: DatasetProfile, derived: Mapping[str, str] | None = None
) -> ProfiledTable:
    """Type and profile a prepared frame as the profiler does an upload; headers and source
    details stay those of the base version. Columns of the base that are gone (derived columns
    whose date column went away) are left out; added columns (derived: name -> fixed type)
    follow, in the frame's order, with their own name as source name."""
    renamed_names = {w.column for w in base.warnings if w.code == "renamed_columns"}
    kept = [c for c in base.columns if c.name in frame.columns]
    known = {c.name for c in kept}
    added = [n for n in frame.columns if n not in known]
    names = [c.name for c in kept] + added
    column_names = ColumnNames(
        names=names,
        source_names=[c.source_name for c in kept] + added,
        renamed=[i for i, name in enumerate(names) if name in renamed_names],
    )
    source = SourceInfo(base.source.file_type, base.source.encoding, base.source.delimiter)
    raw = frame[names].reset_index(drop=True)
    return profile_table(RawTable(raw, column_names, source), derived)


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
    settings: enrich.EnrichSettings | None = None,
) -> list[SuggestedStep]:
    """The cleaning steps (derived columns are left out: they are changed by Enrich only)
    then, with settings, the enrichment steps (group "enrich")."""
    clean = [c for c in columns if not enrich.is_derived(c)]
    found = _clean_suggestions(frame, profile, clean, rule)
    if settings is not None and columns:
        found += suggest.suggestions(frame, columns, settings)
    return found


def _clean_suggestions(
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
