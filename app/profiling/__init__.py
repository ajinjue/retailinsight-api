"""Profiling: types, statistics, quality warnings and role suggestions for a parsed upload."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.ingestion.table import RawTable
from app.profiling import warnings as checks
from app.profiling.roles import RoleSuggestion, suggest_role
from app.profiling.summary import categorical_summary, date_range, numeric_summary, sample_values
from app.profiling.types import TypedColumn, as_text, infer_column
from app.schemas.datasets import ColumnProfile, DatasetProfile, QualityWarning, SourceDetails

PCT_PLACES = 2


@dataclass(frozen=True)
class ProfiledTable:
    frame: pd.DataFrame  # typed columns, ready for Parquet
    profile: DatasetProfile


def _pct(part: int, whole: int) -> float:
    return round(100 * part / whole, PCT_PLACES) if whole else 0.0


DERIVED_ROLE = RoleSuggestion("attribute", 1.0)


def derived_column(raw: pd.Series, kind: str) -> TypedColumn:
    """A column an enrichment step derived: its type is fixed by the step (a year or a week
    stays a category, never a number to add up; net sales and margins are decimals) and it gets
    no quality warnings (holiday_name is empty on most days by design)."""
    if kind == "boolean":
        return TypedColumn("boolean", raw.astype("boolean"))
    if kind == "decimal":  # net sales, margins and unit prices: unrounded numbers
        numbers = pd.to_numeric(raw, errors="coerce").astype(float)
        return TypedColumn("decimal", numbers.where(np.isfinite(numbers)))
    return TypedColumn("category", as_text(raw))


def _column_profile(
    position: int,
    name: str,
    source_name: str,
    column: TypedColumn,
    rows: int,
    derived: bool = False,
) -> ColumnProfile:
    values = column.values
    nulls = int(values.isna().sum())
    present = rows - nulls
    distinct = int(values.dropna().nunique())
    role = (
        DERIVED_ROLE
        if derived
        else suggest_role(
            name,
            column.inferred_type,
            distinct_share=distinct / present if present else 0.0,
            numeric_text=column.numeric_text,
        )
    )
    numeric = date = categorical = None
    if column.inferred_type in ("integer", "decimal"):
        numeric = numeric_summary(values)
    elif column.inferred_type in ("date", "datetime"):
        date = date_range(column)
    elif column.inferred_type in ("category", "boolean"):
        categorical = categorical_summary(values)
    return ColumnProfile(
        position=position,
        name=name,
        source_name=source_name,
        inferred_type=column.inferred_type,
        count=present,
        null_count=nulls,
        null_pct=_pct(nulls, rows),
        distinct_count=distinct,
        numeric=numeric,
        categorical=categorical,
        date_range=date,
        sample_values=sample_values(values),
        suggested_role=role.role,
        role_confidence=role.confidence,
        needs_confirmation=role.needs_confirmation,
    )


def _column_warnings(profile: ColumnProfile, column: TypedColumn) -> list[QualityWarning]:
    found = list(column.warnings)
    for warning in (
        checks.high_missing(profile),
        checks.negative_values(profile, column.values),
        checks.category_variants(profile.name, column.values)
        if profile.inferred_type == "category"
        else None,
    ):
        if warning is not None:
            found.append(warning)
    return found


def profile_table(table: RawTable, derived: Mapping[str, str] | None = None) -> ProfiledTable:
    """derived: the columns enrichment steps added, by name, with their fixed type."""
    fixed = derived or {}
    raw = table.frame
    rows = len(raw)
    names = table.columns
    typed: dict[str, pd.Series] = {}
    columns: list[ColumnProfile] = []
    warnings: list[QualityWarning] = []
    for position, name in enumerate(names.names):
        if name in fixed:
            column = derived_column(raw[name], fixed[name])
        else:
            column = infer_column(name, raw[name], table.source.delimiter)
        typed[name] = column.values.reset_index(drop=True)
        column_profile = _column_profile(
            position, name, names.source_names[position], column, rows, name in fixed
        )
        columns.append(column_profile)
        if name in fixed:
            continue
        if position in names.renamed:
            warnings.append(checks.renamed_column(name, names.source_names[position]))
        warnings.extend(_column_warnings(column_profile, column))
    duplicates = int(raw.duplicated().sum()) if rows else 0
    duplicate_warning = checks.duplicate_rows(duplicates)
    if duplicate_warning is not None:
        warnings.insert(0, duplicate_warning)
    profile = DatasetProfile(
        row_count=rows,
        column_count=len(names.names),
        duplicate_rows=duplicates,
        duplicate_pct=_pct(duplicates, rows),
        source=SourceDetails(
            file_type=table.source.file_type,
            encoding=table.source.encoding,
            delimiter=table.source.delimiter,
        ),
        columns=columns,
        warnings=warnings,
    )
    return ProfiledTable(pd.DataFrame(typed), profile)
