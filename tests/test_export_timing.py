"""How long a capped answer's export re-run takes on the largest allowed dataset (slow marker).

The demo rows are repeated to MAX_ROWS (50,000) through the real upload path; for each tool
that gives long tables, the re-run (tool plus display strings, as app/questions/export.py does)
is timed with the frame in memory (warm), and the Parquet read is timed on its own (the cold
part a cache miss adds, without the Storage download). The numbers are recorded in
docs/build-log.md; the ceilings below only catch a large regression.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from app.analytics.registry import validate_arguments
from app.frames.loader import read_parquet_frame
from app.ingestion.csv_reader import read_csv
from app.ingestion.pipeline import to_parquet
from app.presentation.format import present
from app.presentation.table_export import shown_table, to_csv
from app.profiling import profile_table
from tests.analytics.helpers import DEMO_CSV, dataset
from tests.conftest import make_settings

ROWS = 50_000
SALES = {"column": "sales_amount", "agg": "sum"}
WARM_CEILING_S = 5.0
COLD_CEILING_S = 5.0
TOOLS: list[tuple[str, dict[str, Any]]] = [
    ("group_by_dimension", {"metric": SALES, "dimension": "product_name"}),
    ("time_series_summary", {"metric": SALES, "grain": "day"}),
    ("outlier_check", {"metric": SALES, "grain": "day"}),
    ("top_bottom_n", {"metric": SALES, "dimension": "product_name", "n": 50}),
]


def largest_csv(path: Path = DEMO_CSV) -> bytes:
    header, *rows = path.read_text(encoding="utf-8").splitlines()
    lines = [header] + [rows[i % len(rows)] for i in range(ROWS)]
    return ("\n".join(lines) + "\n").encode("utf-8")


@pytest.mark.slow
def test_an_export_re_run_on_50000_rows() -> None:
    from app.schemas.datasets import DatasetColumn

    profiled = profile_table(read_csv(largest_csv(), make_settings()))
    assert profiled.profile.row_count == ROWS
    parquet = to_parquet(profiled)
    started = time.perf_counter()
    frame = read_parquet_frame(parquet)
    cold_s = time.perf_counter() - started
    columns = [
        DatasetColumn(
            position=c.position,
            column_name=c.name,
            source_name=c.source_name,
            inferred_type=c.inferred_type,
            suggested_role=c.suggested_role,
            role_confidence=c.role_confidence,
            needs_confirmation=False,
            confirmed_role=None,
            description=None,
            unit=None,
        )
        for c in profiled.profile.columns
    ]
    ctx = dataset(frame, columns)
    types = {c.column_name: c.inferred_type for c in columns}
    timings = []
    for name, arguments in TOOLS:
        spec, params = validate_arguments(name, arguments)
        started = time.perf_counter()
        result = present(spec.run(params, ctx), "en-CA", "CAD", types)
        table = shown_table(result)
        assert table is not None
        to_csv(table, "en-CA", "CAD")
        timings.append((name, time.perf_counter() - started, len(table.rows)))
    report = ", ".join(f"{n} {s * 1000:.0f} ms ({r} rows)" for n, s, r in timings)
    print(f"Parquet read {cold_s * 1000:.0f} ms ({len(parquet) / 1e6:.1f} MB); {report}")  # noqa: T201
    assert cold_s < COLD_CEILING_S
    assert all(s < WARM_CEILING_S for _, s, _ in timings)
