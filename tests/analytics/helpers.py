"""Datasets for tool tests, built through the real upload path (CSV reader, profiling, Parquet).

The tools then see exactly the types, roles and dtypes they get in production.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import pandas as pd

from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import DatasetContext
from app.analytics.registry import run_tool
from app.frames.loader import read_parquet_frame
from app.ingestion.csv_reader import read_csv
from app.ingestion.pipeline import to_parquet
from app.profiling import profile_table
from app.schemas.datasets import CONFIRM_BELOW, ColumnRole, DatasetColumn
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[2]
DEMO_CSV = ROOT / "sample-data" / "demo_retail_clean.csv"
NOW = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)

# Six rows over a leap-year month end; one missing store and one missing sale.
SMALL = (
    "day,store,product,sales,units,channel\n"
    "2024-01-30,A,Mug,10,1,Online\n"
    "2024-01-31,A,Tea,20,2,In-store\n"
    "2024-02-01,B,Mug,30,3,Online\n"
    "2024-02-01,,Pot,5,1,Online\n"
    "2024-02-29,B,Tea,,4,Online\n"
    "2024-03-01,C,Mug,40,2,In-store\n"
)


def dataset(frame: pd.DataFrame, columns: list[DatasetColumn], **kwargs: Any) -> ToolContext:
    return ToolContext(DatasetContext(columns=columns, frame=frame), now=NOW, **kwargs)


def from_csv(
    data: bytes | str, roles: dict[str, ColumnRole] | None = None, **kwargs: Any
) -> ToolContext:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    profiled = profile_table(read_csv(raw, make_settings()))
    frame = read_parquet_frame(to_parquet(profiled))
    confirmed = roles or {}
    columns = [
        DatasetColumn(
            position=c.position,
            column_name=c.name,
            source_name=c.source_name,
            inferred_type=c.inferred_type,
            suggested_role=c.suggested_role,
            role_confidence=c.role_confidence,
            needs_confirmation=c.name not in confirmed and c.role_confidence < CONFIRM_BELOW,
            confirmed_role=confirmed.get(c.name),
            description=None,
            unit=None,
        )
        for c in profiled.profile.columns
    ]
    return dataset(frame, columns, **kwargs)


def manual(frame: pd.DataFrame, types: dict[str, str]) -> ToolContext:
    columns = [
        DatasetColumn(
            position=i,
            column_name=name,
            source_name=name,
            inferred_type=types[name],
            suggested_role="date" if types[name] in ("date", "datetime") else "other",
            role_confidence=0.95,
            needs_confirmation=False,
            confirmed_role=None,
            description=None,
            unit=None,
        )
        for i, name in enumerate(frame.columns)
    ]
    return dataset(frame, columns)


@cache
def demo() -> ToolContext:
    return from_csv(DEMO_CSV.read_bytes())


def small() -> ToolContext:
    return from_csv(SMALL)


def call(name: str, ctx: ToolContext, **arguments: Any) -> ToolResult:
    """Run a tool and check the result is strict JSON (no NaN or infinity anywhere)."""
    result = run_tool(name, arguments, ctx)
    text = result.model_dump_json()
    json.loads(text, parse_constant=_reject)
    assert result.tool_name == name
    return result


def _reject(name: str) -> None:
    raise AssertionError(f"non-JSON constant {name} in a tool result")


def sales(agg: str = "sum", column: str = "sales") -> dict[str, str]:
    return {"column": column, "agg": agg}


def no_nan(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(no_nan(v) for v in value.values())
    if isinstance(value, list):
        return all(no_nan(v) for v in value)
    return True
