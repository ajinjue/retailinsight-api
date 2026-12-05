"""The synthetic datasets and fixtures (scripts/generate_data.py) are reproducible and consistent.

Fast tests check the committed files against their checksums and check the expected profiles
independently with plain pandas, so a mistake in the generator's own profile code is caught.
The slow test regenerates everything from the seed in a temporary folder.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import statistics
import sys
from types import ModuleType
from typing import Any

import pandas as pd
import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
UPLOADS = FIXTURES / "uploads"
CLEAN_CSV = ROOT / "sample-data" / "demo_retail_clean.csv"
MESSY_CSV = ROOT / "sample-data" / "demo_retail_messy.csv"
MESSY_XLSX = ROOT / "sample-data" / "demo_retail_messy.xlsx"


def load_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "generate_data", ROOT / "scripts" / "generate_data.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["generate_data"] = module  # dataclasses look up their defining module
    spec.loader.exec_module(module)
    return module


def read_json(path: pathlib.Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    return load_generator()


@pytest.fixture(scope="module")
def clean() -> pd.DataFrame:
    return pd.read_csv(CLEAN_CSV, encoding="utf-8")


# ----- reproducibility -----


def test_committed_files_match_their_checksums(generator: ModuleType) -> None:
    expected = read_json(ROOT / generator.CHECKSUMS)
    actual = {name: generator.file_checksum(ROOT / name) for name in expected}
    assert generator.compare(expected, actual) == []
    # Every fixture data file is covered, so nothing changes unnoticed.
    on_disk = {
        p.relative_to(ROOT).as_posix()
        for folder in (ROOT / "sample-data", UPLOADS, FIXTURES / "edge")
        for p in folder.iterdir()
    } | {p.relative_to(ROOT).as_posix() for p in FIXTURES.glob("expected_profile_*.json")}
    assert on_disk == set(expected)


@pytest.mark.slow
def test_regenerating_with_the_seed_gives_the_same_checksums(
    generator: ModuleType, tmp_path: pathlib.Path
) -> None:
    expected = read_json(ROOT / generator.CHECKSUMS)
    actual = generator.checksums(tmp_path, generator.generate(tmp_path))
    assert generator.compare(expected, actual) == []


def test_xlsx_checksum_ignores_compression_but_not_content(
    generator: ModuleType, tmp_path: pathlib.Path
) -> None:
    import zipfile

    source = UPLOADS / "clean_xlsxwriter.xlsx"
    stored = tmp_path / "stored.xlsx"
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as dst:
        for info in src.infolist():
            dst.writestr(info.filename, src.read(info))
    assert generator.file_checksum(stored) == generator.file_checksum(source)
    with zipfile.ZipFile(stored, "a") as archive:
        archive.writestr("extra.xml", b"<x/>")
    assert generator.file_checksum(stored) != generator.file_checksum(source)


@pytest.mark.parametrize(
    "path", sorted([*UPLOADS.glob("*.xlsx"), MESSY_XLSX]), ids=lambda p: p.name
)
def test_xlsx_members_have_no_platform_newlines(path: pathlib.Path) -> None:
    # A writer that goes through text files on Windows would store CRLF and change the checksum.
    import zipfile

    with zipfile.ZipFile(path) as archive:
        assert [n for n in archive.namelist() if b"\r\n" in archive.read(n)] == []


# ----- expected profiles, checked independently with pandas -----


def test_clean_profile_matches_pandas(clean: pd.DataFrame) -> None:
    profile = read_json(FIXTURES / "expected_profile_clean.json")
    assert profile["rows"] == len(clean)
    assert profile["column_names"] == list(clean.columns)
    assert profile["duplicate_rows"] == int(clean.duplicated().sum()) == 0
    check_columns(clean, profile["column_profiles"])


def test_sample_profile_matches_the_first_1000_clean_lines(clean: pd.DataFrame) -> None:
    profile = read_json(FIXTURES / "expected_profile_clean_sample.json")
    sample = clean.head(1000)
    assert profile["rows"] == len(sample) == 1000
    check_columns(sample, profile["column_profiles"])


def check_columns(frame: pd.DataFrame, profiles: dict[str, Any]) -> None:
    for column, expected in profiles.items():
        series = frame[column]
        assert expected["missing"] == int(series.isna().sum()), column
        assert expected["unique"] == series.nunique(), column
        if expected["type"] in ("integer", "decimal"):
            assert expected["count"] == series.count()
            for key, value in {
                "mean": series.mean(),
                "median": series.median(),
                "min": series.min(),
                "max": series.max(),
                "std": series.std(ddof=1),
            }.items():
                assert expected[key] == pytest.approx(float(value), abs=1e-6), (column, key)
            assert expected["sum"] == pytest.approx(round(float(series.sum()), 2), abs=0.005)
        elif expected["type"] == "date":
            assert [expected["min"], expected["max"]] == [series.min(), series.max()]
        elif expected["type"] == "category":
            counts = series.value_counts()
            top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:5]
            assert expected["top_values"] == [[k, int(v)] for k, v in top], column


def test_messy_profile_matches_pandas() -> None:
    profile = read_json(FIXTURES / "expected_profile_messy.json")
    raw = pd.read_csv(MESSY_CSV, dtype=str, keep_default_na=False, encoding="utf-8")
    assert profile["rows"] == len(raw)
    assert profile["duplicate_rows"] == int(raw.duplicated().sum())
    assert profile["missing"] == {c: int((raw[c] == "").sum()) for c in raw.columns}
    injected = profile["injected"]
    assert injected["negative_quantities"] == int(raw["quantity"].str.startswith("-").sum())
    assert injected["currency_strings"] == {
        c: int(raw[c].str.startswith("$").sum()) for c in ("unit_price", "sales_amount")
    }
    assert {"electronics ", "Elec."} <= set(injected["category_variants"])
    assert set(injected["date_formats"]) == {"iso", "ymd_slash", "mon_d_y", "d_mon_y", "missing"}


def test_messy_file_is_the_clean_file_plus_its_duplicates(clean: pd.DataFrame) -> None:
    messy = read_json(FIXTURES / "expected_profile_messy.json")
    manifest = read_json(ROOT / "sample-data" / "manifest.json")
    assert manifest["clean_rows"] == len(clean)
    assert messy["rows"] - messy["duplicate_rows"] == len(clean)
    assert messy["duplicate_rows"] == pytest.approx(0.02 * len(clean), abs=1)


@pytest.mark.slow  # reading 20,000 rows of .xlsx takes several seconds
def test_messy_xlsx_holds_the_same_missing_cells_as_the_csv() -> None:
    profile = read_json(FIXTURES / "expected_profile_messy.json")
    sheet = pd.read_excel(MESSY_XLSX)
    assert len(sheet) == profile["rows"]
    assert {c: int(n) for c, n in sheet.isna().sum().items()} == profile["missing"]
    assert int(sheet.duplicated().sum()) == profile["duplicate_rows"]


# ----- the clean data has the documented shape -----


def test_clean_data_has_the_documented_shape(clean: pd.DataFrame) -> None:
    manifest = read_json(ROOT / "sample-data" / "manifest.json")
    assert 19_000 <= len(clean) <= 21_000
    assert "profit_amount" not in clean.columns
    assert clean["product_id"].nunique() == 120
    assert clean["category"].nunique() == 8
    assert clean["sales_channel"].nunique() == 3
    assert clean["store_location"].nunique() == 4
    assert clean["transaction_id"].is_unique
    gross = (clean["quantity"] * clean["unit_price"]).round(2)
    assert (gross - clean["sales_amount"]).abs().max() < 0.005  # sales_amount is gross
    assert (clean["discount_amount"] < clean["sales_amount"]).all()
    assert (clean["cost_amount"] < clean["sales_amount"]).all()

    daily = clean.groupby("transaction_date")["sales_amount"].sum()
    typical = statistics.median(daily)
    for day in manifest["outlier_days"]:
        assert daily[day] > 2.5 * typical, day
    # Weekly seasonality on line counts (sales per day are noisier): Saturday busiest, Monday
    # quietest, as WEEKDAY_FACTOR sets.
    lines = clean.groupby("transaction_date").size()
    weekday = lines.groupby(pd.to_datetime(lines.index).day_of_week).mean()
    assert weekday.idxmax() == 5
    assert weekday.idxmin() == 0
    monthly = daily.groupby(pd.to_datetime(daily.index).to_period("M")).sum()
    assert str(monthly.idxmax()) == "2025-12"  # the holiday peak


# ----- platform variants read back to the same values -----


def _normalised(frame: pd.DataFrame, **date_options: Any) -> pd.DataFrame:
    frame = frame.copy()
    frame["transaction_date"] = pd.to_datetime(frame["transaction_date"], **date_options).dt.date
    return frame.reset_index(drop=True)


VARIANTS: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "clean_crlf.csv": ({}, {}),
    "clean_utf8_bom.csv": ({"encoding": "utf-8-sig"}, {}),
    "clean_cp1252.csv": ({"encoding": "cp1252"}, {}),
    "clean_semicolon_fr_ca.csv": ({"sep": ";", "decimal": ",", "encoding": "utf-8-sig"}, {}),
    "clean_semicolon_eu.csv": (
        {"sep": ";", "decimal": ",", "encoding": "cp1252"},
        {"format": "%d/%m/%Y"},
    ),
    "clean_tab.tsv": ({"sep": "\t"}, {}),
    "clean_openpyxl.xlsx": ({}, {}),
    "clean_xlsxwriter.xlsx": ({}, {}),
}


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_platform_variant_reads_back_to_the_clean_sample(clean: pd.DataFrame, name: str) -> None:
    read_options, date_options = VARIANTS[name]
    path = UPLOADS / name
    frame = pd.read_excel(path) if path.suffix == ".xlsx" else pd.read_csv(path, **read_options)
    expected = _normalised(clean.head(1000))
    pd.testing.assert_frame_equal(_normalised(frame, **date_options), expected, check_dtype=False)


def test_platform_variants_have_their_byte_level_traits() -> None:
    def data(name: str) -> bytes:
        return (UPLOADS / name).read_bytes()

    assert b"\r\n" in data("clean_crlf.csv")
    assert data("clean_utf8_bom.csv").startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in data("clean_utf8_bom.csv")
    cp1252 = data("clean_cp1252.csv")
    assert b"\x80" in cp1252 and "é".encode("cp1252") in cp1252  # euro sign and accents
    assert "é".encode() not in cp1252  # not UTF-8
    assert b";" in data("clean_semicolon_eu.csv").splitlines()[0]
    assert b"\t" in data("clean_tab.tsv").splitlines()[0]


# ----- edge-case fixtures -----


def test_edge_fixtures_contain_their_traps() -> None:
    edge = FIXTURES / "edge"
    headers = (edge / "headers_blank_duplicate_emoji.csv").read_text(encoding="utf-8")
    first = headers.splitlines()[0].split(",")
    assert first[0] == "" and first[4].strip() == ""
    assert first.count("sales_amount") == 2
    assert any("📦" in h for h in first)
    values = pd.read_csv(edge / "nan_infinite.csv")["sales_amount"]
    assert values.isna().sum() >= 2
    assert (values == float("inf")).any() and (values == float("-inf")).any()
    long_cells = pd.read_csv(edge / "long_text.csv")["note"]
    assert long_cells.str.len().max() > 32_767  # above Excel's cell limit
    dst = (edge / "dst_toronto.csv").read_text(encoding="utf-8")
    assert "2025-03-09 02:30:00" in dst and "2025-11-02 01:30:00" in dst
