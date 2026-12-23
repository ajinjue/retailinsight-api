"""Enrichment steps: which columns each adds, how they are named and derived, and how earlier
derived columns are re-derived so they never go stale (PRD 10.8, owner decisions 2026-12-22).

Every derived column carries a derivation (stored in dataset_columns.derivation_json): the
operation, its output name, the source column, the formula and, for calendar features, the
country and region codes, the holidays package version and the hemisphere. The registry turns
a derivation back into values, so a later Clean re-computes every derived column from its
source (rows a drop removes take their derived values with them), and a refresh of calendar
features replaces only the step's own columns. A column of the file is never overwritten: a
name it already uses gets "_from_<date column>" (and "_2", "_3" when that is taken too).

Each operation is an OperationSpec in OPERATIONS: the order it runs in, the types its source
columns must keep, and how a derivation (or a step) turns back into values. Re-deriving follows
that order, so a column derived from another derived column sees its refreshed values.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from app.analytics.params import (
    DatasetContext,
    ParameterError,
    StaleColumn,
    calendar_dates,
    date_column,
)
from app.errors import InvalidParametersError
from app.preparation.enrich import calendar, date_parts
from app.preparation.enrich.place import (
    Place,
    Resolution,
    accepted_regions,
    country_name,
    place_label,
)
from app.preparation.enrich.place import region_name as place_region_name
from app.preparation.enrich.texts import count, counted, text
from app.presentation.format import format_date
from app.schemas.datasets import ColumnRole, DatasetColumn
from app.schemas.preparation import (
    AddCalendarFeatures,
    AddDateParts,
    AddedColumn,
    Blocked,
    BlockedReason,
    CalendarCounts,
    DerivedRefresh,
    EnrichStep,
    ExampleRow,
    HolidayChange,
    HolidayDay,
    StepEffect,
    SuggestedStep,
)

DERIVED_ROLE: ColumnRole = "attribute"
DATE_TYPES = frozenset({"date", "datetime"})
MAX_HOLIDAYS_LISTED = 60
MAX_NOTE_CHANGES = 10  # changed holidays named in the note (the count gives them all)
MAX_EXAMPLES = 5


class EnrichRefusedError(InvalidParametersError):
    """An enrichment step that cannot run (422 with the message, in the business locale)."""

    def __init__(self, blocked: Blocked) -> None:
        self.blocked = blocked
        super().__init__(blocked.message)


@dataclass(frozen=True)
class EnrichSettings:
    """What enrichment reads besides the data: the resolved business place and the caps."""

    resolution: Resolution
    locale: str
    max_columns: int
    max_cells: int


@dataclass
class Derived:
    """The values of one operation's columns (by output name) and their derivations."""

    columns: dict[str, pd.Series]
    derivations: dict[str, dict[str, Any]]
    holidays: dict[date, str] = field(default_factory=dict)


def _blocked(reason: BlockedReason, locale: str, **fields: str) -> Blocked:
    return Blocked(reason=reason, message=text(reason, locale, **fields))


def is_derived(column: DatasetColumn) -> bool:
    return column.is_derived and column.derivation is not None


def derived_names(columns: Sequence[DatasetColumn]) -> frozenset[str]:
    return frozenset(c.column_name for c in columns if is_derived(c))


def source_date_column(columns: Sequence[DatasetColumn], frame: pd.DataFrame) -> str | None:
    """The dataset's date column, as the analysis tools choose it (confirmed or auto-accepted
    role "date", exactly one), so derived days are the days the tools count."""
    try:
        return date_column(DatasetContext(columns=columns, frame=frame)).column_name
    except ParameterError:
        return None


# ----- derivation -----


def _formula(template: str, source: str, place: str = "", hemisphere: str = "") -> str:
    return template.format(source=source, place=place, hemisphere=hemisphere)


def _date_parts(days: pd.Series, source: str) -> Derived:
    columns = date_parts.derive(days)
    derivations = {
        output: {
            "operation": "add_date_parts",
            "output": output,
            "source": source,
            "formula": _formula(date_parts.FORMULAS[output], source),
        }
        for output in columns
    }
    return Derived(columns, derivations)


def _calendar(days: pd.Series, source: str, place: Place) -> Derived:
    result = calendar.derive(days, place)
    where = place_label(place.country, place.region)
    common = {
        "country": place.country,
        "region": place.region,
        "categories": list(calendar.CATEGORIES),
        "holidays_version": calendar.package_version(),
        "hemisphere": result.hemisphere,
    }
    derivations = {
        output: {
            "operation": "add_calendar_features",
            "output": output,
            "source": source,
            "formula": _formula(calendar.FORMULAS[output], source, where, result.hemisphere or ""),
            **common,
        }
        for output in result.columns
    }
    return Derived(result.columns, derivations, result.holidays)


def _derive_date_parts(
    frame: pd.DataFrame, recorded: Mapping[str, Any], place: Place | None
) -> Derived:
    source = str(recorded["source"])
    return _date_parts(calendar_dates(frame[source]), source)


def _derive_calendar(
    frame: pd.DataFrame, recorded: Mapping[str, Any], place: Place | None
) -> Derived:
    assert place is not None  # noqa: S101 - callers resolve the place first
    source = str(recorded["source"])
    return _calendar(calendar_dates(frame[source]), source, place)


@dataclass(frozen=True)
class OperationSpec:
    """One enrichment operation: when it runs, what its source must stay, how it derives."""

    operation: str
    order: int  # enrichment steps and re-derivation run in this order
    source_types: frozenset[str]  # a recorded source of another type removes the columns
    derive: Callable[[pd.DataFrame, Mapping[str, Any], Place | None], Derived]
    types: Mapping[str, str]  # output -> the fixed column type of the result
    uses_place: bool = False
    roles: Mapping[str, ColumnRole] = field(default_factory=dict)  # output -> role

    def role(self, output: str) -> ColumnRole:
        return self.roles.get(output, DERIVED_ROLE)


OPERATIONS: dict[str, OperationSpec] = {
    spec.operation: spec
    for spec in (
        OperationSpec(
            "add_date_parts",
            0,
            DATE_TYPES,
            _derive_date_parts,
            {o: "boolean" if o == "is_weekend" else "category" for o in date_parts.OUTPUTS},
        ),
        OperationSpec(
            "add_calendar_features",
            1,
            DATE_TYPES,
            _derive_calendar,
            {o: "boolean" if o.startswith("is_") else "category" for o in calendar.OUTPUTS},
            uses_place=True,
        ),
    )
}
PLACE_OPERATIONS = frozenset(o for o, spec in OPERATIONS.items() if spec.uses_place)


def derive(
    operation: str, frame: pd.DataFrame, recorded: Mapping[str, Any], place: Place | None
) -> Derived:
    """The values and derivations of an operation's columns; recorded holds its source and
    parameters (a derivation, or a step's parameters)."""
    return OPERATIONS[operation].derive(frame, recorded, place)


def output_type(derivation: Mapping[str, Any]) -> str:
    """The fixed column type of a derived column, from its derivation."""
    spec = OPERATIONS[str(derivation["operation"])]
    return spec.types[str(derivation["output"])]


def output_role(derivation: Mapping[str, Any]) -> ColumnRole:
    """The role a derived column gets, set by its step (PRD 10.8)."""
    return OPERATIONS[str(derivation["operation"])].role(str(derivation["output"]))


def recorded_place(derivation: Mapping[str, Any]) -> Place | None:
    country = derivation.get("country")
    if not isinstance(country, str):
        return None
    region = derivation.get("region")
    return Place(country, region if isinstance(region, str) else None)


# ----- names -----


def column_names(
    outputs: Sequence[str],
    source: str,
    existing: Sequence[str],
    own: Mapping[str, str],
) -> dict[str, tuple[str, bool, bool]]:
    """output -> (stored name, renamed, replaces). own maps an output to the name of this
    operation's earlier derived column, which is replaced; any other column keeps its name and
    the new column gets "<output>_from_<source>" (then "_2", "_3", ...)."""
    taken = set(existing) - set(own.values())
    names: dict[str, tuple[str, bool, bool]] = {}
    for output in outputs:
        if output in own:
            names[output] = (own[output], own[output] != output, True)
            continue
        name = output
        if name in taken:
            name = f"{output}_from_{source}"
            n = 2
            while name in taken:
                name = f"{output}_from_{source}_{n}"
                n += 1
        taken.add(name)
        names[output] = (name, name != output, False)
    return names


def _own_columns(columns: Sequence[DatasetColumn], operation: str) -> dict[str, str]:
    return {
        str(c.derivation["output"]): c.column_name
        for c in columns
        if is_derived(c) and c.derivation and c.derivation.get("operation") == operation
    }


# ----- checks -----


def place_problem(settings: EnrichSettings) -> Blocked | None:
    resolution = settings.resolution
    if resolution.problem is None:
        return None
    if resolution.problem == "region_unknown":
        # The country was recognised; region_unknown is only returned with it known.
        country = resolution.country or ""
        return _blocked(
            "region_unknown",
            settings.locale,
            country=country_name(country, settings.locale),
            regions=", ".join(accepted_regions(country, settings.locale)),
        )
    return _blocked(resolution.problem, settings.locale)


def step_problem(
    step: EnrichStep,
    columns: Sequence[DatasetColumn],
    frame: pd.DataFrame,
    settings: EnrichSettings,
) -> Blocked | None:
    """Why the step cannot run on this frame (None: it can)."""
    source = source_date_column(columns, frame)
    if source is None or step.column != source:
        return _blocked("no_date_column", settings.locale)
    days = calendar_dates(frame[source]).dropna()
    if days.empty:
        return _blocked("no_dated_rows", settings.locale)
    if isinstance(step, AddCalendarFeatures):
        first, last = days.min().date(), days.max().date()
        if not calendar.years_supported(first, last):
            return _blocked(
                "dates_out_of_range",
                settings.locale,
                first=format_date(first, settings.locale),
                last=format_date(last, settings.locale),
            )
        return place_problem(settings)
    return None


def size_problem(rows: int, column_count: int, settings: EnrichSettings) -> Blocked | None:
    """The same caps as an upload (settings.max_columns, max_cells), checked before anything is
    applied, so a preparation never fails halfway."""
    locale = settings.locale
    if column_count > settings.max_columns:
        return _blocked(
            "too_many_columns",
            locale,
            count=count(column_count, locale),
            limit=count(settings.max_columns, locale),
        )
    if rows * column_count > settings.max_cells:
        return _blocked(
            "too_many_cells",
            locale,
            count=count(rows * column_count, locale),
            limit=count(settings.max_cells, locale),
        )
    return None


def outputs_of(step: EnrichStep, settings: EnrichSettings) -> list[str]:
    if isinstance(step, AddDateParts):
        return list(date_parts.OUTPUTS)
    place = settings.resolution.place
    outputs = list(calendar.OUTPUTS)
    if place is None or calendar.hemisphere(place.country) is None:
        outputs.remove("season")
    return outputs


def new_column_count(
    steps: Sequence[EnrichStep], columns: Sequence[DatasetColumn], settings: EnrichSettings
) -> int:
    """How many columns the enrichment steps add (refreshed columns are not new)."""
    added = 0
    for step in steps:
        own = _own_columns(columns, step.operation)
        added += sum(1 for o in outputs_of(step, settings) if o not in own)
    return added


# ----- running a step -----


def _differs(before: pd.Series, after: pd.Series) -> pd.Series:
    old, new = before.astype(object), after.astype(object)
    old_missing, new_missing = old.isna(), new.isna()
    same = (old_missing & new_missing) | (~old_missing & ~new_missing & (old == new))
    return ~same.fillna(False).astype(bool)


def _cell(value: Any) -> Any:
    if value is None or value is pd.NA or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    return value


def _holiday_list(holidays: Mapping[date, str], place: Place, locale: str) -> list[HolidayDay]:
    days = sorted(holidays)[:MAX_HOLIDAYS_LISTED]
    french = calendar.french_names(place, days) if locale.startswith("fr") else {}
    return [
        HolidayDay(
            date=d.isoformat(),
            name=holidays[d],
            date_display=format_date(d, locale),
            name_display=french.get(d, holidays[d]),
        )
        for d in days
    ]


def calendar_counts(
    place: Place, holidays: Mapping[date, str], season_added: bool, locale: str
) -> CalendarCounts:
    name = country_name(place.country, locale)
    notes = []
    resolution_note = None
    if place.region is None:
        resolution_note = "region_ignored" if place.region_ignored else "national_only"
        notes.append(text(resolution_note, locale, country=name))
    if not season_added:
        notes.append(text("no_season", locale, country=name))
    return CalendarCounts(
        country=place.country,
        region=place.region,
        country_name=name,
        region_name=place_region_name(place.country, place.region, locale)
        if place.region
        else None,
        national_only=place.region is None,
        season_added=season_added,
        holidays_version=calendar.package_version(),
        holidays=_holiday_list(holidays, place, locale),
        holiday_count=len(holidays),
        notes=notes,
    )


@dataclass
class StepRun:
    frame: pd.DataFrame
    effect: StepEffect
    derivations: dict[str, dict[str, Any]]  # stored column name -> derivation


def run_step(
    frame: pd.DataFrame,
    step: EnrichStep,
    columns: Sequence[DatasetColumn],
    settings: EnrichSettings,
) -> StepRun:
    """Add (or refresh) the step's columns; existing columns and the row count never change."""
    problem = step_problem(step, columns, frame, settings)
    if problem is not None:
        raise EnrichRefusedError(problem)
    place = settings.resolution.place
    derived = derive(step.operation, frame, {"source": step.column}, place)
    names = column_names(
        list(derived.columns),
        step.column,
        list(frame.columns),
        _own_columns(columns, step.operation),
    )
    updates: dict[str, pd.Series] = {}
    changed: dict[str, pd.Series] = {}
    added: list[AddedColumn] = []
    derivations: dict[str, dict[str, Any]] = {}
    for output, values in derived.columns.items():
        name, renamed, replaces = names[output]
        updates[name] = values
        before = frame[name] if replaces else pd.Series(None, index=frame.index, dtype=object)
        changed[name] = _differs(before, values)
        derivations[name] = derived.derivations[output]
        added.append(
            AddedColumn(
                name=name,
                output=output,
                renamed=renamed,
                replaces=replaces,
                role=OPERATIONS[step.operation].role(output),
                formula=derived.derivations[output]["formula"],
            )
        )
    # Refreshed columns the place no longer produces (season after a move to the tropics).
    stale_own = [
        n for o, n in _own_columns(columns, step.operation).items() if o not in derived.columns
    ]
    result = frame.drop(columns=[n for n in stale_own if n in frame.columns]).assign(**updates)
    changes = pd.DataFrame(changed)
    rows = changes.any(axis=1)
    example_columns = [step.column, *updates]
    examples = [
        ExampleRow(
            row_number=int(str(label)) + 1,
            before=[_cell(frame.at[label, step.column])]
            + [_cell(frame.at[label, n]) if n in frame.columns else None for n in updates],
            after=[_cell(result.at[label, c]) for c in example_columns],
        )
        for label in rows.index[rows][:MAX_EXAMPLES]
    ]
    counts = None
    if isinstance(step, AddCalendarFeatures):
        assert place is not None  # noqa: S101 - step_problem checked it
        counts = calendar_counts(
            place, derived.holidays, "season" in derived.columns, settings.locale
        )
    notes = [
        text("renamed", settings.locale, output=a.output, name=a.name)
        for a in added
        if a.renamed and not a.replaces
    ]
    if counts is not None:
        counts = counts.model_copy(update={"notes": [*counts.notes, *notes]})
    effect = StepEffect(
        operation=step.operation,
        columns=[step.column],
        rows_changed=int(rows.sum()),
        cells_changed=int(changes.to_numpy().sum()),
        example_columns=example_columns,
        examples=examples,
        added_columns=added,
        calendar=counts,
    )
    return StepRun(result, effect, derivations)


# ----- re-deriving after the other steps -----


def _holiday_changes(old: Mapping[date, str], new: Mapping[date, str]) -> list[HolidayChange]:
    changes = []
    for day in sorted(set(old) | set(new)):
        if day not in new:
            changes.append(HolidayChange(date=day.isoformat(), change="removed", name=old[day]))
        elif day not in old:
            changes.append(HolidayChange(date=day.isoformat(), change="added", name=new[day]))
        elif old[day] != new[day]:
            changes.append(HolidayChange(date=day.isoformat(), change="renamed", name=new[day]))
    return changes


def _flagged(
    frame: pd.DataFrame, flag: str | None, name: str | None, source: str
) -> dict[date, str]:
    """The holidays a frame's calendar columns flag, by date."""
    if flag is None or flag not in frame.columns:
        return {}
    days = calendar_dates(frame[source])
    flagged = frame[flag].astype("boolean").fillna(False).astype(bool) & days.notna()
    names = frame[name] if name is not None and name in frame.columns else None
    found: dict[date, str] = {}
    for label in frame.index[flagged]:
        found[days[label].date()] = str(names[label]) if names is not None else ""
    return found


@dataclass
class Refreshed:
    frame: pd.DataFrame
    derivations: dict[str, dict[str, Any]]
    report: DerivedRefresh | None


@dataclass
class _Refresh:
    """What re-deriving the groups found, gathered for the report."""

    updates: dict[str, pd.Series] = field(default_factory=dict)
    derivations: dict[str, dict[str, Any]] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    rows_changed: pd.Series | None = None
    version: str | None = None
    holiday_changes: list[HolidayChange] = field(default_factory=list)


def _groups(
    frame: pd.DataFrame, columns: Sequence[DatasetColumn], replaced: frozenset[str]
) -> dict[tuple[str, str], list[DatasetColumn]]:
    groups: dict[tuple[str, str], list[DatasetColumn]] = {}
    for c in columns:
        if is_derived(c) and c.column_name in frame.columns and c.column_name not in replaced:
            derivation = c.derivation or {}
            key = (str(derivation["operation"]), str(derivation["source"]))
            groups.setdefault(key, []).append(c)
    return groups


def _refresh_group(
    frame: pd.DataFrame, operation: str, source: str, group: list[DatasetColumn], out: _Refresh
) -> None:
    recorded = group[0].derivation or {}
    place = recorded_place(recorded) if operation in PLACE_OPERATIONS else None
    derived = derive(operation, frame, recorded, place)
    by_output = {str((c.derivation or {})["output"]): c.column_name for c in group}
    for output, name in by_output.items():
        if output not in derived.columns:  # pragma: no cover - the same place, the same outputs
            out.removed.append(name)
            continue
        values = derived.columns[output]
        changed = _differs(frame[name], values)
        out.rows_changed = changed if out.rows_changed is None else out.rows_changed | changed
        out.updates[name] = values
        out.derivations[name] = derived.derivations[output]
    if place is not None and recorded.get("holidays_version") != calendar.package_version():
        out.version = calendar.package_version()
        before = _flagged(
            frame, by_output.get("is_public_holiday"), by_output.get("holiday_name"), source
        )
        # Only days with rows can be flagged: a holiday on a day without sales (closed) is not
        # a change, whatever the package says.
        with_rows = set(calendar_dates(frame[source]).dropna().dt.date)
        after = {d: n for d, n in derived.holidays.items() if d in with_rows}
        out.holiday_changes += _holiday_changes(before, after)


def _notes(out: _Refresh, locale: str) -> list[str]:
    notes = []
    if out.removed:
        notes.append(counted("removed", len(out.removed), locale, columns=", ".join(out.removed)))
    if out.holiday_changes:
        listed = out.holiday_changes[:MAX_NOTE_CHANGES]
        changes = "; ".join(
            text(f"change.{c.change}", locale, date=format_date(c.date, locale), name=c.name or "")
            for c in listed
        ) + ("; …" if len(out.holiday_changes) > len(listed) else "")
        notes.append(
            counted(
                "holiday_changes",
                len(out.holiday_changes),
                locale,
                version=out.version or "",
                count=count(len(out.holiday_changes), locale),
                changes=changes,
            )
        )
    return notes


def refresh(
    frame: pd.DataFrame,
    columns: Sequence[DatasetColumn],
    replaced: frozenset[str],
    locale: str,
) -> Refreshed:
    """Re-derive every earlier derived column of the frame from its derivation (the place it
    recorded, not the current profile: a changed place is a stale column, refreshed only by the
    user). replaced: columns an enrichment step of the same request already wrote. A column
    whose source is gone or no longer a date is removed."""
    groups = _groups(frame, columns, replaced)
    if not groups:
        return Refreshed(frame, {}, None)
    types = {c.column_name: c.inferred_type for c in columns}
    out = _Refresh()
    working = frame
    ordered = sorted(groups.items(), key=lambda item: OPERATIONS[item[0][0]].order)
    for (operation, source), group in ordered:
        spec = OPERATIONS[operation]
        if (
            source not in working.columns
            or source in out.removed
            or types.get(source) not in spec.source_types
        ):
            out.removed += [c.column_name for c in group]
            continue
        _refresh_group(working, operation, source, group, out)
        written = {c.column_name for c in group} & set(out.updates)
        working = working.assign(**{name: out.updates[name] for name in written})
    result = frame.drop(columns=out.removed).assign(**out.updates)
    report = DerivedRefresh(
        columns=sorted(out.updates),
        rows_changed=int(out.rows_changed.sum()) if out.rows_changed is not None else 0,
        removed=out.removed,
        holidays_version=out.version,
        holiday_changes=out.holiday_changes[:MAX_HOLIDAYS_LISTED],
        notes=_notes(out, locale),
    )
    return Refreshed(result, out.derivations, report)


# ----- staleness (new questions only) -----


def stale_columns(
    columns: Sequence[DatasetColumn], resolution: Resolution
) -> dict[str, StaleColumn]:
    """Calendar columns whose recorded place differs from the profile's resolved place (codes,
    never the typed text: "canada" and "Canada" are the same)."""
    now = resolution.place.codes() if resolution.place is not None else None
    found: dict[str, StaleColumn] = {}
    for c in columns:
        if not is_derived(c) or (c.derivation or {}).get("operation") not in PLACE_OPERATIONS:
            continue
        place = recorded_place(c.derivation or {})
        if place is None:
            continue
        if now != place.codes():
            found[c.column_name] = StaleColumn(
                c.column_name,
                place.codes(),
                now,
                resolution.country if resolution.problem == "region_unknown" else None,
            )
    return found


# ----- suggestions -----


def _needs(step: EnrichStep, columns: Sequence[DatasetColumn], settings: EnrichSettings) -> bool:
    """Whether the step adds something: its columns are missing, or (calendar features) they
    were built for another place or holidays version than the current ones."""
    own = [
        c
        for c in columns
        if is_derived(c) and (c.derivation or {}).get("operation") == step.operation
    ]
    if not own:
        return True
    if not isinstance(step, AddCalendarFeatures):
        return False
    derivation = own[0].derivation or {}
    place = settings.resolution.place
    if place is None:
        return True  # shown blocked: the profile must be fixed first
    recorded = recorded_place(derivation)
    if recorded is None or recorded.codes() != place.codes():
        return True
    return derivation.get("holidays_version") != calendar.package_version()


def suggestions(
    frame: pd.DataFrame, columns: Sequence[DatasetColumn], settings: EnrichSettings
) -> list[SuggestedStep]:
    """The enrichment steps for the Enrich tab, ticked when they can run, else blocked with
    what to fix. A step whose columns exist and are current is not suggested again."""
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
        if not _needs(step, columns, settings):
            continue
        blocked = step_problem(step, columns, frame, settings)
        if blocked is None:
            added = new_column_count([*ticked, step], columns, settings)
            blocked = size_problem(len(frame), len(frame.columns) + added, settings)
        if blocked is not None:
            found.append(
                SuggestedStep(step=step, group="enrich", selected=False, rows=0, blocked=blocked)
            )
            continue
        run = run_step(frame, step, columns, settings)
        ticked.append(step)
        found.append(
            SuggestedStep(
                step=step,
                group="enrich",
                selected=True,
                rows=run.effect.rows_changed,
                added_columns=run.effect.added_columns,
                calendar=run.effect.calendar,
            )
        )
    return found
