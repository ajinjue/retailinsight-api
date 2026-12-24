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
    effective_role,
)
from app.errors import InvalidParametersError
from app.preparation.enrich import bands, calendar, date_parts, measures, money
from app.preparation.enrich.place import (
    Place,
    Resolution,
    accepted_regions,
    country_name,
    place_label,
)
from app.preparation.enrich.place import region_name as place_region_name
from app.preparation.enrich.texts import count, counted, text
from app.presentation.format import format_date, format_limit
from app.schemas.datasets import ColumnRole, DatasetColumn
from app.schemas.preparation import (
    AddCalendarFeatures,
    AddDateParts,
    AddedColumn,
    AddGrossMargin,
    AddNetSales,
    AddUnitPrice,
    AddValueBands,
    Blocked,
    BlockedReason,
    CalendarCounts,
    DerivedRefresh,
    EnrichStep,
    ExampleRow,
    HolidayChange,
    HolidayDay,
    StepChoice,
    StepEffect,
    StepRequirement,
    SuggestedStep,
)

DERIVED_ROLE: ColumnRole = "attribute"
DATE_TYPES = frozenset({"date", "datetime"})
NUMBER_TYPES = frozenset({"integer", "decimal"})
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
    currency: str | None = None  # the business currency, for band limits of money columns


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


def _measure(operation: str) -> Callable[[pd.DataFrame, Mapping[str, Any], Place | None], Derived]:
    def derive(frame: pd.DataFrame, recorded: Mapping[str, Any], place: Place | None) -> Derived:
        values = measures.derive(operation, frame, recorded)
        return Derived(values.columns, values.derivations)

    return derive


def _same_name(output: str, source: str) -> str:
    return output


def _band_name(output: str, source: str) -> str:
    return f"{source}_band"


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
    name: Callable[[str, str], str] = _same_name  # (output, source) -> the preferred name
    per_column: bool = False  # one step per source column (value bands)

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
        OperationSpec(
            "add_net_sales",
            2,
            NUMBER_TYPES,
            _measure("add_net_sales"),
            {money.NET_SALES: "decimal"},
            roles={money.NET_SALES: "net_revenue"},
        ),
        OperationSpec(
            "add_unit_price",
            3,
            NUMBER_TYPES,
            _measure("add_unit_price"),
            {money.UNIT_PRICE: "decimal"},
            roles={money.UNIT_PRICE: "unit_price"},
        ),
        OperationSpec(
            "add_gross_margin",
            4,
            NUMBER_TYPES,
            _measure("add_gross_margin"),
            {money.GROSS_PROFIT: "decimal", money.GROSS_MARGIN_PCT: "decimal"},
            roles={money.GROSS_PROFIT: "profit", money.GROSS_MARGIN_PCT: "margin"},
        ),
        OperationSpec(
            "add_value_bands",
            5,
            NUMBER_TYPES,
            _measure("add_value_bands"),
            {bands.OUTPUT: "category"},
            name=_band_name,
            per_column=True,
        ),
    )
}
MEASURE_STEPS = (AddNetSales, AddGrossMargin, AddUnitPrice, AddValueBands)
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
    preferred: Callable[[str, str], str] = _same_name,
) -> dict[str, tuple[str, bool, bool]]:
    """output -> (stored name, renamed, replaces). own maps an output to the name of this
    operation's earlier derived column, which is replaced; any other column keeps its name and
    the new column gets "<name>_from_<source>" (then "_2", "_3", ...). preferred gives the
    name an output is stored under when it is free (its own name; "<column>_band" for bands)."""
    taken = set(existing) - set(own.values())
    names: dict[str, tuple[str, bool, bool]] = {}
    for output in outputs:
        wanted = preferred(output, source)
        if output in own:
            names[output] = (own[output], own[output] != wanted, True)
            continue
        name = wanted
        if name in taken:
            name = f"{wanted}_from_{source}"
            n = 2
            while name in taken:
                name = f"{wanted}_from_{source}_{n}"
                n += 1
        taken.add(name)
        names[output] = (name, name != wanted, False)
    return names


def _own_columns(
    columns: Sequence[DatasetColumn], operation: str, source: str | None = None
) -> dict[str, str]:
    """output -> stored name of the operation's earlier columns (of that source only, for an
    operation run once per column)."""
    per_column = OPERATIONS[operation].per_column
    return {
        str(c.derivation["output"]): c.column_name
        for c in columns
        if is_derived(c)
        and c.derivation
        and c.derivation.get("operation") == operation
        and (not per_column or c.derivation.get("source") == source)
    }


def _own_of(step: EnrichStep, columns: Sequence[DatasetColumn]) -> dict[str, str]:
    return _own_columns(columns, step.operation, step.column)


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
    added: Mapping[str, Mapping[str, Any]] | None = None,
) -> Blocked | None:
    """Why the step cannot run on this frame (None: it can). added: the derivations of the
    earlier enrichment steps of the same request (the margin may use their net sales)."""
    if isinstance(step, MEASURE_STEPS):
        return measures.problem(step, columns, frame, added or {}, settings.locale)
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


def missing_choice(step: EnrichStep, locale: str) -> str | None:
    """The 422 message when the user has not made the step's choice (net sales definition)."""
    if isinstance(step, MEASURE_STEPS):
        return measures.missing_choice(step, locale)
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
    if not isinstance(step, AddCalendarFeatures):
        return list(OPERATIONS[step.operation].types)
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
        own = _own_of(step, columns)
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


def _recorded(
    step: EnrichStep,
    columns: Sequence[DatasetColumn],
    frame: pd.DataFrame,
    added: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """What the step's derivation records besides its values (its source, inputs, choices)."""
    if isinstance(step, MEASURE_STEPS):
        return measures.params(step, columns, frame, added)
    return {"source": step.column}


def _read_columns(step: EnrichStep, recorded: Mapping[str, Any]) -> list[str]:
    """The columns the step reads, shown before its own in the examples."""
    inputs = recorded.get("inputs")
    if isinstance(inputs, Mapping):
        return list(dict.fromkeys(str(v) for v in inputs.values()))
    return [step.column]


def _examples(
    frame: pd.DataFrame, result: pd.DataFrame, rows: pd.Series, read: list[str], new: list[str]
) -> list[ExampleRow]:
    return [
        ExampleRow(
            row_number=int(str(label)) + 1,
            before=[_cell(frame.at[label, c]) for c in read]
            + [_cell(frame.at[label, n]) if n in frame.columns else None for n in new],
            after=[_cell(result.at[label, c]) for c in [*read, *new]],
        )
        for label in rows.index[rows][:MAX_EXAMPLES]
    ]


def _added_columns(
    step: EnrichStep, derived: Derived, names: Mapping[str, tuple[str, bool, bool]]
) -> list[AddedColumn]:
    spec = OPERATIONS[step.operation]
    return [
        AddedColumn(
            name=names[output][0],
            output=output,
            renamed=names[output][1],
            replaces=names[output][2],
            role=spec.role(output),
            formula=derived.derivations[output]["formula"],
        )
        for output in derived.columns
    ]


def _step_counts(
    step: EnrichStep,
    frame: pd.DataFrame,
    derived: Derived,
    recorded: Mapping[str, Any],
    settings: EnrichSettings,
    notes: list[str],
) -> dict[str, Any]:
    """The step's own counts for the preview (calendar, money or bands), with notes."""
    locale = settings.locale
    values = measures.Values(derived.columns, derived.derivations)
    if isinstance(step, AddCalendarFeatures):
        place = settings.resolution.place
        assert place is not None  # noqa: S101 - step_problem checked it
        found = calendar_counts(place, derived.holidays, "season" in derived.columns, locale)
        return {"calendar": found.model_copy(update={"notes": [*found.notes, *notes]})}
    if isinstance(step, AddValueBands):
        bands_found = measures.band_counts(
            frame, values, locale, _band_currency(recorded, settings)
        )
        return {"bands": bands_found.model_copy(update={"notes": [*bands_found.notes, *notes]})}
    if isinstance(step, AddNetSales | AddGrossMargin | AddUnitPrice):
        found_money = measures.money_counts(step, frame, values, recorded, locale)
        return {"money": found_money.model_copy(update={"notes": [*found_money.notes, *notes]})}
    return {}


def _band_currency(recorded: Mapping[str, Any], settings: EnrichSettings) -> str | None:
    """Band limits of a money column are shown in the business currency."""
    return settings.currency if recorded.get("money") else None


def run_step(
    frame: pd.DataFrame,
    step: EnrichStep,
    columns: Sequence[DatasetColumn],
    settings: EnrichSettings,
    added: Mapping[str, Mapping[str, Any]] | None = None,
) -> StepRun:
    """Add (or refresh) the step's columns; existing columns and the row count never change.
    added: the derivations of the earlier enrichment steps of the same request."""
    earlier = added or {}
    problem = step_problem(step, columns, frame, settings, earlier)
    if problem is not None:
        raise EnrichRefusedError(problem)
    missing = missing_choice(step, settings.locale)
    if missing is not None:
        raise InvalidParametersError(missing)
    recorded = _recorded(step, columns, frame, earlier)
    derived = derive(step.operation, frame, recorded, settings.resolution.place)
    own = _own_of(step, columns)
    spec = OPERATIONS[step.operation]
    names = column_names(list(derived.columns), step.column, list(frame.columns), own, spec.name)
    stored = {output: name for output, (name, _, _) in names.items()}
    updates = {names[o][0]: v for o, v in derived.columns.items()}
    changed = {
        names[o][0]: _differs(
            frame[names[o][0]] if names[o][2] else pd.Series(None, index=frame.index, dtype=object),
            v,
        )
        for o, v in derived.columns.items()
    }
    derivations = {
        names[o][0]: measures.resolve_outputs(d, stored) for o, d in derived.derivations.items()
    }
    derived = Derived(
        derived.columns,
        {o: measures.resolve_outputs(d, stored) for o, d in derived.derivations.items()},
        derived.holidays,
    )
    columns_added = _added_columns(step, derived, names)
    # Refreshed columns the step no longer produces (season after a move to the tropics).
    stale_own = [n for o, n in own.items() if o not in derived.columns]
    result = frame.drop(columns=[n for n in stale_own if n in frame.columns]).assign(**updates)
    changes = pd.DataFrame(changed)
    rows = changes.any(axis=1)
    read = _read_columns(step, recorded)
    notes = [
        text("renamed", settings.locale, output=a.output, name=a.name)
        for a in columns_added
        if a.renamed and not a.replaces
    ]
    effect = StepEffect(
        operation=step.operation,
        columns=read,
        rows_changed=int(rows.sum()),
        cells_changed=int(changes.to_numpy().sum()),
        example_columns=[*read, *updates],
        examples=_examples(frame, result, rows, read, list(updates)),
        added_columns=columns_added,
        **_step_counts(step, frame, derived, recorded, settings, notes),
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
    removed_measures: list[str] = field(default_factory=list)  # their number inputs are gone
    # Equal-group bands whose limits moved: (name, old limits, new limits, derivation).
    band_changes: list[tuple[str, list[float], list[float], Mapping[str, Any]]] = field(
        default_factory=list
    )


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
    derived = Derived(
        derived.columns,
        {o: measures.resolve_outputs(d, by_output) for o, d in derived.derivations.items()},
        derived.holidays,
    )
    if operation == "add_value_bands":
        old, new = recorded.get("limits"), derived.derivations[bands.OUTPUT]["limits"]
        if old != new:
            out.band_changes.append((by_output[bands.OUTPUT], list(old or []), list(new), recorded))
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


def _notes(out: _Refresh, locale: str, currency: str | None) -> list[str]:
    notes = []
    dates = [n for n in out.removed if n not in out.removed_measures]
    if dates:
        notes.append(counted("removed", len(dates), locale, columns=", ".join(dates)))
    if out.removed_measures:
        notes.append(
            counted(
                "removed_inputs",
                len(out.removed_measures),
                locale,
                columns=", ".join(out.removed_measures),
            )
        )
    for name, old, new, recorded in out.band_changes:
        shown = currency if recorded.get("money") else None
        notes.append(
            text(
                "bands.changed",
                locale,
                name=name,
                old=" / ".join(format_limit(v, locale, shown) for v in old),
                new=" / ".join(format_limit(v, locale, shown) for v in new),
            )
        )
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
    currency: str | None = None,
) -> Refreshed:
    """Re-derive every earlier derived column of the frame from its derivation (the place it
    recorded, not the current profile: a changed place is a stale column, refreshed only by the
    user). replaced: columns an enrichment step of the same request already wrote. A column
    whose source or an input is gone, removed or of another type (no longer a date, no longer
    a number) is removed, and so are the columns read from it. Groups run in operation order,
    so a margin reads the net sales refreshed before it."""
    groups = _groups(frame, columns, replaced)
    if not groups:
        return Refreshed(frame, {}, None)
    types = {c.column_name: c.inferred_type for c in columns}
    out = _Refresh()
    working = frame
    ordered = sorted(groups.items(), key=lambda item: OPERATIONS[item[0][0]].order)
    for (operation, source), group in ordered:
        spec = OPERATIONS[operation]
        recorded = group[0].derivation or {}
        inputs = recorded.get("inputs")
        needed = {source, *(inputs.values() if isinstance(inputs, Mapping) else ())}
        if any(
            name not in working.columns
            or name in out.removed
            or types.get(name) not in spec.source_types
            for name in needed
        ):
            out.removed += [c.column_name for c in group]
            if not spec.uses_place and spec.source_types == NUMBER_TYPES:
                out.removed_measures += [c.column_name for c in group]
            continue
        _refresh_group(working, operation, source, group, out)
        working = working.assign(
            **{
                c.column_name: out.updates[c.column_name]
                for c in group
                if c.column_name in out.updates
            }
        )
    result = frame.drop(columns=out.removed).assign(**out.updates)
    report = DerivedRefresh(
        columns=sorted(out.updates),
        rows_changed=int(out.rows_changed.sum()) if out.rows_changed is not None else 0,
        removed=out.removed,
        holidays_version=out.version,
        holiday_changes=out.holiday_changes[:MAX_HOLIDAYS_LISTED],
        notes=_notes(out, locale, currency),
    )
    return Refreshed(result, out.derivations, report)


# ----- staleness (new questions only) -----


def stale_columns(
    columns: Sequence[DatasetColumn], resolution: Resolution
) -> dict[str, StaleColumn]:
    """Calendar columns whose recorded place differs from the profile's resolved place (codes,
    never the typed text: "canada" and "Canada" are the same), money or band columns read
    from a column that no longer holds the role it was read for (or whose role another column
    now holds too), and every column read from a stale column (a margin on stale net sales, a
    band of a stale margin; security review of feat/enrich-money, M1)."""
    found = _stale_own(columns, resolution)
    while True:
        more = {
            c.column_name: StaleColumn(c.column_name, ("", None), None, kind="source", source=hit)
            for c in columns
            if is_derived(c)
            and c.column_name not in found
            and (hit := next((n for n in measures.read_columns(c.derivation) if n in found), None))
        }
        if not more:
            return found
        found |= more


def _stale_own(columns: Sequence[DatasetColumn], resolution: Resolution) -> dict[str, StaleColumn]:
    """Columns stale for a reason of their own (their place, or an input's role)."""
    now = resolution.place.codes() if resolution.place is not None else None
    found: dict[str, StaleColumn] = {}
    for c in columns:
        changed = measures.source_change(c.derivation or {}, columns) if is_derived(c) else None
        if changed is not None:
            found[c.column_name] = StaleColumn(
                c.column_name, ("", None), None, kind="source", source=changed[0], role=changed[1]
            )
            continue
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
