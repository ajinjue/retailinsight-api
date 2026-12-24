"""Grouping by a value band column added by Enrich (owner decisions 2026-12-23): the groups
come out Low, Medium, High (blank last) with a rank by value, as calendar groups do, and the
grouping carries the band limits so every label can show them ("Low (up to $51.49)"). The
website sorts bar charts by value; the labels keep the bands readable there."""

from __future__ import annotations

from typing import Any

import pandas as pd

from app.schemas.datasets import DatasetColumn

BANDS = ("Low", "Medium", "High")


def band_fields(column: DatasetColumn) -> dict[str, Any] | None:
    """grouping["bands"] for a band column: its limits and whether they are amounts of money;
    None for any other column."""
    derivation = column.derivation if column.is_derived else None
    if not derivation or derivation.get("operation") != "add_value_bands":
        return None
    limits = derivation.get("limits")
    if not isinstance(limits, list) or len(limits) != 2:
        return None
    return {"bands": {"limits": [float(v) for v in limits], "money": bool(derivation.get("money"))}}


def band_order(table: pd.DataFrame, *, descending: bool) -> pd.DataFrame:
    """The groups Low, Medium, High (others and blank last) with a rank by value."""
    order = {k: i for i, k in enumerate(BANDS)}
    position = table["key"].map(lambda k: order.get(k, len(order)))
    ordered = table.assign(_pos=position).sort_values("_pos", kind="stable")
    values = pd.to_numeric(ordered["value"], errors="coerce").astype(float)
    ranks = values.rank(method="first", ascending=not descending, na_option="bottom")
    ordered = ordered.assign(rank=ranks.astype(int)).drop(columns="_pos").reset_index(drop=True)
    return ordered[["rank", *[c for c in ordered.columns if c != "rank"]]]
