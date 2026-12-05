"""Worst-case memory of one upload (validate, parse, profile, Parquet) under tracemalloc.

The file has MAX_CELLS cells (50,000 rows x 40 columns) and stays under MAX_CSV_MB: integer,
decimal, date, category and high-cardinality text columns. tracemalloc counts Python and NumPy
allocations (PyArrow's own memory pool is not included). The measured peak is recorded in
docs/build-log.md; the ceiling below leaves room under the 512 MB of the Render free tier.
"""

from __future__ import annotations

import tracemalloc

import pytest

from app.ingestion.pipeline import prepare_upload
from tests.conftest import make_settings

ROWS, COLUMNS = 50_000, 40
CEILING_MB = 350


def worst_case_csv() -> bytes:
    header = (
        [f"n{i}" for i in range(26)]
        + [f"d{i}" for i in range(4)]
        + [f"c{i}" for i in range(5)]
        + ["date1", "date2"]
        + ["id1", "id2", "id3"]
    )
    assert len(header) == COLUMNS
    lines = [",".join(header)]
    for r in range(ROWS):
        ints = [str((r * 7 + i) % 997) for i in range(26)]
        decimals = [f"{(r + i) % 97}.{i}" for i in range(4)]
        categories = ["abcde"[(r + i) % 5] for i in range(5)]
        dates = [f"2025-{1 + r % 12:02d}-{1 + r % 28:02d}"] * 2
        ids = [f"r{r}", f"s{r}", f"t{r}"]
        lines.append(",".join(ints + decimals + categories + dates + ids))
    return ("\n".join(lines) + "\n").encode("utf-8")


@pytest.mark.slow
def test_worst_case_upload_memory() -> None:
    settings = make_settings()
    data = worst_case_csv()
    assert len(data) <= settings.max_csv_mb * 1024 * 1024
    assert settings.max_cells == ROWS * COLUMNS
    tracemalloc.start()
    try:
        prepared = prepare_upload("worst.csv", data, settings)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    peak_mb = peak / (1024 * 1024)
    print(f"upload peak traced memory: {peak_mb:.0f} MB for {len(data) / 1e6:.1f} MB of CSV")  # noqa: T201
    assert prepared.profiled.profile.row_count == ROWS
    assert peak_mb < CEILING_MB
