"""Enriched versions as the apply route makes them: steps run, the frame profiled and stored
as Parquet, and the columns carrying is_derived and their derivation (as the repository writes
them)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any

import pandas as pd

from app.db.repositories.datasets import DERIVED_ROLE, NewDataset, new_dataset_columns
from app.frames.loader import read_parquet_frame
from app.ingestion.csv_reader import read_csv
from app.ingestion.pipeline import to_parquet
from app.preparation.enrich.place import resolve
from app.preparation.enrich.registry import EnrichSettings
from app.preparation.numbers import currency_rule
from app.preparation.runner import Prepared, prepare, profile_result
from app.profiling import ProfiledTable, profile_table
from app.schemas.datasets import ColumnRole, DatasetColumn
from app.schemas.preparation import (
    AddCalendarFeatures,
    AddDateParts,
    AddGrossMargin,
    AddNetSales,
    PrepStep,
)
from tests.analytics.helpers import DEMO_CSV
from tests.conftest import make_settings

CAD = currency_rule("CAD", "en-CA")


def settings_for(
    country: str | None = "Canada",
    region: str | None = "Ontario",
    locale: str = "en-CA",
    max_columns: int = 100,
    max_cells: int = 2_000_000,
) -> EnrichSettings:
    return EnrichSettings(resolve(country, region), locale, max_columns, max_cells, "CAD")


def columns_of(
    profiled: ProfiledTable,
    derived: dict[str, dict[str, Any]] | None = None,
    roles: Mapping[str, ColumnRole] | None = None,
) -> list[DatasetColumn]:
    found = derived or {}
    given = roles or {}
    columns = new_dataset_columns(
        NewDataset(uuid.uuid4(), uuid.uuid4(), "n", "f", "csv", "o", "p", 1, profiled.profile)
    )
    return [
        c.model_copy(
            update={
                "is_derived": True,
                "derivation": found[c.column_name],
                "confirmed_role": given.get(c.column_name, DERIVED_ROLE),
            }
        )
        if c.column_name in found
        else c
        for c in columns
    ]


def both_steps(column: str = "transaction_date") -> list[PrepStep]:
    return [
        AddDateParts(operation="add_date_parts", column=column),
        AddCalendarFeatures(operation="add_calendar_features", column=column),
    ]


@dataclass(frozen=True)
class Version:
    profiled: ProfiledTable
    frame: pd.DataFrame  # as stored and read back
    columns: list[DatasetColumn]
    prepared: Prepared | None = None


def uploaded(data: bytes) -> Version:
    profiled = profile_table(read_csv(data, make_settings()))
    return Version(profiled, read_parquet_frame(to_parquet(profiled)), columns_of(profiled))


def applied(
    base: Version, steps: list[PrepStep], settings: EnrichSettings | None = None
) -> Version:
    """The next version, as the apply route stores it."""
    chosen = settings or settings_for()
    prepared = prepare(base.frame, steps, CAD, base.columns, chosen)
    profiled = profile_result(prepared.frame, base.profiled.profile, prepared.derived_types())
    frame = read_parquet_frame(to_parquet(profiled))
    carried = {c.column_name: c for c in base.columns}
    columns = [
        c.model_copy(update={"confirmed_role": carried[c.column_name].confirmed_role})
        if c.column_name in carried and not c.is_derived
        else c
        for c in columns_of(profiled, prepared.derivations, prepared.derived_roles())
    ]
    return Version(profiled, frame, columns, prepared)


@cache
def demo_v1() -> Version:
    return uploaded(DEMO_CSV.read_bytes())


@cache
def demo_enriched() -> Version:
    """The clean demo with date parts and calendar features for Canada, Ontario."""
    return applied(demo_v1(), both_steps())


@cache
def demo_eval_enriched() -> Version:
    """The demo_enriched evaluation dataset as eval/world.py makes it: date parts, calendar
    features, net sales (sales_amount - discount_amount) and gross margin on net sales."""
    money: list[PrepStep] = [
        AddNetSales(
            operation="add_net_sales",
            column="sales_amount",
            discount_column="discount_amount",
            definition="subtract_discount",
        ),
        AddGrossMargin(
            operation="add_gross_margin", column="sales_amount", cost_column="cost_amount"
        ),
    ]
    return applied(demo_v1(), [*both_steps(), *money])
