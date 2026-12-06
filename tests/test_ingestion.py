"""Parsing and profiling known answers (PRD FR-05, FR-09 to FR-11).

The expected values come from scripts/generate_data.py (tests/fixtures/expected_profile_*.json),
computed independently with exact fractions. Every platform variant in tests/fixtures/uploads/
must give the same profile as the clean file.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.config import Settings
from app.errors import InvalidFileError
from app.ingestion.csv_reader import decode, detect_delimiter, read_csv
from app.ingestion.filenames import dataset_name, extension_of, safe_filename
from app.ingestion.headers import column_names
from app.ingestion.table import RawTable, SourceInfo
from app.ingestion.validate import check_upload
from app.ingestion.xlsx_reader import read_xlsx
from app.profiling import profile_table
from app.schemas.datasets import DatasetProfile
from tests.conftest import make_settings

ROOT = Path(__file__).parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
UPLOADS = sorted((FIXTURES / "uploads").iterdir())


@pytest.fixture(scope="module")
def settings() -> Settings:
    return make_settings()


def profile_of(path: Path, settings: Settings) -> DatasetProfile:
    data = path.read_bytes()
    raw = read_xlsx(data, settings) if path.suffix == ".xlsx" else read_csv(data, settings)
    return profile_table(raw).profile


def expected(name: str) -> dict[str, Any]:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    result: dict[str, Any] = json.loads(text)
    return result


def assert_matches_clean_profile(profile: DatasetProfile, answer: dict[str, Any]) -> None:
    assert profile.row_count == answer["rows"]
    assert profile.column_count == answer["columns"]
    assert profile.duplicate_rows == answer["duplicate_rows"]
    assert [c.name for c in profile.columns] == answer["column_names"]
    for column in profile.columns:
        want = answer["column_profiles"][column.name]
        assert column.inferred_type == want["type"], column.name
        assert column.null_count == want["missing"], column.name
        assert column.null_pct == want["missing_pct"], column.name
        assert column.distinct_count == want["unique"], column.name
        if want["type"] in ("integer", "decimal"):
            assert column.numeric is not None
            got = column.numeric.model_dump()
            for key in ("count", "mean", "median", "min", "max", "std", "sum"):
                assert got[key] == pytest.approx(want[key], abs=1e-6), (column.name, key)
        if want["type"] == "date":
            assert column.date_range is not None
            assert (column.date_range.min, column.date_range.max) == (want["min"], want["max"])
        if want["type"] == "category":
            assert column.categorical is not None
            top = [[t.value, t.count] for t in column.categorical.top_values]
            assert top[: len(want["top_values"])] == want["top_values"], column.name
            assert column.categorical.unique_count == want["unique"]
            assert len(column.categorical.top_values) == min(10, want["unique"])


def comparable(profile: DatasetProfile) -> dict[str, Any]:
    """The profile without what legitimately differs between file formats."""
    data = profile.model_dump(mode="json", exclude={"source"})
    data["warnings"] = [w for w in data["warnings"] if w["code"] != "decimal_comma"]
    return data


# ----- known answers -----


@pytest.mark.parametrize("path", UPLOADS, ids=lambda p: p.name)
def test_every_platform_variant_matches_the_clean_sample(path: Path, settings: Settings) -> None:
    profile = profile_of(path, settings)
    assert_matches_clean_profile(profile, expected("expected_profile_clean_sample.json"))
    assert [w.code for w in profile.warnings if w.code != "decimal_comma"] == []


def test_all_platform_variants_give_the_same_profile(settings: Settings) -> None:
    reference = comparable(profile_of(FIXTURES / "uploads" / "clean_crlf.csv", settings))
    for path in UPLOADS:
        assert comparable(profile_of(path, settings)) == reference, path.name


@pytest.mark.parametrize(
    ("name", "encoding", "delimiter"),
    [
        ("clean_cp1252.csv", "cp1252", ","),
        ("clean_crlf.csv", "utf-8", ","),
        ("clean_semicolon_eu.csv", "cp1252", ";"),
        ("clean_semicolon_fr_ca.csv", "utf-8-sig", ";"),
        ("clean_tab.tsv", "utf-8", "\t"),
        ("clean_utf8_bom.csv", "utf-8-sig", ","),
    ],
)
def test_encoding_and_delimiter_are_detected(
    name: str, encoding: str, delimiter: str, settings: Settings
) -> None:
    profile = profile_of(FIXTURES / "uploads" / name, settings)
    assert (profile.source.encoding, profile.source.delimiter) == (encoding, delimiter)


def test_decimal_comma_columns_are_flagged(settings: Settings) -> None:
    profile = profile_of(FIXTURES / "uploads" / "clean_semicolon_fr_ca.csv", settings)
    flagged = {w.column for w in profile.warnings if w.code == "decimal_comma"}
    assert flagged == {"unit_price", "discount_amount", "sales_amount", "cost_amount"}
    assert all(w.severity == "info" for w in profile.warnings if w.code == "decimal_comma")


@pytest.mark.slow
def test_full_clean_file_matches_its_known_answer(settings: Settings) -> None:
    profile = profile_of(ROOT / "sample-data" / "demo_retail_clean.csv", settings)
    assert_matches_clean_profile(profile, expected("expected_profile_clean.json"))


def assert_messy_known_answer(profile: DatasetProfile) -> None:
    answer = expected("expected_profile_messy.json")
    assert profile.row_count == answer["rows"]
    assert profile.duplicate_rows == answer["duplicate_rows"]
    assert {c.name: c.null_count for c in profile.columns} == answer["missing"]
    warnings = {(w.code, w.column): w for w in profile.warnings}
    assert warnings[("duplicate_rows", None)].count == 398
    assert warnings[("duplicate_rows", None)].suggestion == "remove_exact_duplicates"
    injected = answer["injected"]
    for column, count in injected["currency_strings"].items():
        warning = warnings[("mixed_types", column)]
        assert (warning.count, warning.suggestion) == (count, "convert_to_numeric")
    assert warnings[("negative_values", "quantity")].count == injected["negative_quantities"]
    variants = warnings[("category_variants", "category")]
    assert set(variants.values) == set(injected["category_variants"])
    assert variants.count == sum(injected["category_variants"].values())
    assert variants.suggestion == "merge_category_variants"
    assert warnings[("mixed_date_formats", "transaction_date")].count == 4
    date_column = next(c for c in profile.columns if c.name == "transaction_date")
    assert date_column.inferred_type == "date"
    roles = {c.name: (c.suggested_role, c.needs_confirmation) for c in profile.columns}
    assert roles["sales_amount"] == ("revenue", True)  # mixed text: confirm before use


def test_messy_csv_known_answer(settings: Settings) -> None:
    assert_messy_known_answer(profile_of(ROOT / "sample-data" / "demo_retail_messy.csv", settings))


@pytest.mark.slow
def test_messy_xlsx_known_answer(settings: Settings) -> None:
    assert_messy_known_answer(profile_of(ROOT / "sample-data" / "demo_retail_messy.xlsx", settings))


def test_role_suggestions_for_the_demo_columns(settings: Settings) -> None:
    profile = profile_of(FIXTURES / "uploads" / "clean_crlf.csv", settings)
    roles = {c.name: c.suggested_role for c in profile.columns}
    assert roles == {
        "transaction_id": "identifier",
        "transaction_date": "date",
        "product_id": "identifier",
        "product_name": "product",
        "category": "category",
        "quantity": "quantity",
        "unit_price": "unit_price",
        "discount_amount": "discount",
        "sales_amount": "revenue",
        "cost_amount": "cost",
        "sales_channel": "channel",
        "store_location": "location",
        "payment_method": "attribute",
    }
    ambiguous = {c.name for c in profile.columns if c.needs_confirmation}
    assert ambiguous == {"payment_method"}
    assert all(0 <= c.role_confidence <= 1 for c in profile.columns)


# ----- smaller cases -----


def csv_profile(text: str, settings: Settings, encoding: str = "utf-8") -> DatasetProfile:
    return profile_table(read_csv(text.encode(encoding), settings)).profile


def column(profile: DatasetProfile, name: str) -> Any:
    return next(c for c in profile.columns if c.name == name)


def test_encodings_are_tried_in_order() -> None:
    assert decode("é".encode())[1] == "utf-8"
    assert decode(b"\xef\xbb\xbf" + "é".encode())[1] == "utf-8-sig"
    assert decode("€".encode("cp1252"))[1] == "cp1252"
    assert decode(b"\x81")[1] == "latin-1"  # undefined in Windows-1252


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
def test_delimiter_detection(delimiter: str) -> None:
    text = delimiter.join(["a", "b", "c"]) + "\n" + delimiter.join(["1", "x, y", "3"]) + "\n"
    if delimiter == ",":
        text = 'a,b,c\n1,"x, y",3\n'
    assert detect_delimiter(text) == delimiter


def test_crlf_lf_and_quoted_newlines(settings: Settings) -> None:
    lf = csv_profile('id,note\n1,"line one\nline two"\n2,x\n', settings)
    crlf = csv_profile('id,note\r\n1,"line one\r\nline two"\r\n2,x\r\n', settings)
    assert lf.row_count == crlf.row_count == 2


def test_long_text_fixture_parses(settings: Settings) -> None:
    profile = profile_of(FIXTURES / "edge" / "long_text.csv", settings)
    assert profile.row_count == 3
    assert all(len(str(v)) <= 100 for c in profile.columns for v in c.sample_values)


def test_ambiguous_decimal_comma_stays_text(settings: Settings) -> None:
    profile = csv_profile('id,amount\n1,"1,234"\n2,"5,678"\n', settings)
    amount = column(profile, "amount")
    assert amount.inferred_type in ("category", "string")
    warning = next(w for w in profile.warnings if w.column == "amount")
    assert (warning.code, warning.suggestion) == ("decimal_comma", "convert_to_numeric")


def test_decimal_comma_with_thousands_separator(settings: Settings) -> None:
    profile = csv_profile("id;amount\n1;1.234,50\n2;12,25\n3;7\n", settings)
    assert column(profile, "amount").numeric.sum == 1253.75


@pytest.mark.parametrize(
    ("values", "first"),
    [
        (["13/01/2025", "02/03/2025"], "2025-01-13"),  # day first: 13 cannot be a month
        (["01/13/2025", "02/03/2025"], "2025-01-13"),  # month first
    ],
)
def test_slash_dates_pick_day_or_month_first(
    values: list[str], first: str, settings: Settings
) -> None:
    profile = csv_profile("d\n" + "\n".join(values) + "\n", settings)
    assert column(profile, "d").inferred_type == "date"
    assert column(profile, "d").date_range.min == first


def test_mostly_dates_are_flagged_not_converted(settings: Settings) -> None:
    rows = [f"2025-06-{d:02d}" for d in range(1, 10)] + ["soon"]
    profile = csv_profile("d\n" + "\n".join(rows) + "\n", settings)
    warning = next(w for w in profile.warnings if w.code == "unparseable_dates")
    assert (warning.count, warning.suggestion) == (1, "parse_dates")


def test_datetime_booleans_and_leading_zeros(settings: Settings) -> None:
    profile = csv_profile(
        "ts,flag,zip\n2025-06-01 10:30:00,true,01234\n2025-06-02 11:00:00,False,02345\n", settings
    )
    assert column(profile, "ts").inferred_type == "datetime"
    assert column(profile, "flag").inferred_type == "boolean"
    assert column(profile, "zip").inferred_type == "string"  # leading zeros kept as text


def test_high_missing_warning(settings: Settings) -> None:
    profile = csv_profile("a,b\n1,\n2,\n3,x\n4,y\n", settings)
    warning = next(w for w in profile.warnings if w.code == "high_missing")
    assert (warning.column, warning.count, warning.suggestion) == ("b", 2, "fill_missing")


def test_header_names_are_unique_and_never_blank() -> None:
    names = column_names(["", "Sales", "sales", " ", "column_4", "a\x07b", "x" * 150])
    assert names.names == [
        "column_1",
        "Sales",
        "sales_2",
        "column_4_2",
        "column_4",
        "ab",
        "x" * 100,
    ]
    assert names.source_names[3] == " "
    assert names.renamed == [0, 2, 3, 5, 6]


@pytest.mark.parametrize(
    ("raw", "filename", "name"),
    [
        ("../../x.csv", "x.csv", "x"),
        ("C:\\a\\b.csv", "b.csv", "b"),
        ("tab\tand\x00nul\x1f.csv", "tabandnul.csv", "tabandnul"),
        ("  spaced .xlsx ", "spaced .xlsx", "spaced"),
        ("", "upload", "upload"),
        (None, "upload", "upload"),
        ("../", "upload", "upload"),
        (".hidden", ".hidden", ".hidden"),
        ("y" * 300 + ".csv", "y" * 255, "y" * 200),
    ],
)
def test_safe_names(raw: str | None, filename: str, name: str) -> None:
    assert safe_filename(raw) == filename
    assert dataset_name(safe_filename(raw)) == name


def test_extension_comes_from_the_base_name() -> None:
    assert extension_of("archive.tar/file.CSV") == "csv"
    assert extension_of("noext") == ""
    assert extension_of(".csv") == ""


def test_daylight_saving_fixture_keeps_mixed_offsets_as_text(settings: Settings) -> None:
    profile = profile_of(FIXTURES / "edge" / "dst_toronto.csv", settings)
    stamps = column(profile, "transaction_datetime")
    # Naive local times and explicit offsets are not silently merged; time-zone handling is
    # decided by the analytics layer with the business profile's time zone.
    assert stamps.inferred_type == "string"
    assert stamps.null_count == 0
    assert column(profile, "sales_amount").numeric.sum == 145.0


@given(st.lists(st.text(max_size=12), min_size=1, max_size=30))
def test_column_names_are_always_unique_and_non_blank(headers: list[str]) -> None:
    names = column_names(headers)
    assert len(names.names) == len(headers)
    assert all(name.strip() for name in names.names)
    assert len({name.casefold() for name in names.names}) == len(names.names)
    assert names.source_names == headers


@given(
    st.lists(
        st.one_of(
            st.none(),
            st.integers(-1000, 1000),
            st.floats(allow_nan=True, allow_infinity=True),
            st.sampled_from(["", "NaN", "inf", "x", "1,5", "2025-06-01", "true"]),
        ),
        min_size=1,
        max_size=40,
    )
)
def test_profile_counts_add_up_and_stay_json_safe(cells: list[object]) -> None:
    frame = pd.DataFrame({"value": pd.Series(cells, dtype=object)})
    table = RawTable(frame, column_names(["value"]), SourceInfo("xlsx"))
    profiled = profile_table(table)
    profile = profiled.profile
    only = profile.columns[0]
    assert only.count + only.null_count == len(cells)
    assert len(profiled.frame) == len(cells)
    json.dumps(profile.model_dump(mode="json"), allow_nan=False)  # raises on NaN or inf


# ----- XLSX safety (security review 2026-12-05) -----


def _xlsx_with(replace: dict[str, bytes]) -> bytes:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["name", "amount"])
    sheet.append(["Mug", 3])
    buffer = io.BytesIO()
    workbook.save(buffer)
    source = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            target.writestr(info.filename, replace.get(info.filename, source.read(info)))
        for name, data in replace.items():
            if name not in source.namelist():
                target.writestr(name, data)
    return out.getvalue()


def test_huge_shared_strings_part_is_refused_before_parsing(settings: Settings) -> None:
    big = b"<sst>" + b"<si><t>a</t></si>" * (21 * 1024 * 1024 // 17) + b"</sst>"
    data = _xlsx_with({"xl/sharedStrings.xml": big})
    assert len(data) < 5 * 1024 * 1024
    with pytest.raises(InvalidFileError, match="too much text"):
        check_upload("book.xlsx", data, settings)


def test_xml_entity_expansion_is_refused(settings: Settings) -> None:
    entities = b"".join(
        b'<!ENTITY %s "%s">' % (bytes([98 + i]), (b"&%s;" % bytes([97 + i])) * 10) for i in range(8)
    )
    sheet = (
        b'<?xml version="1.0"?><!DOCTYPE worksheet [<!ENTITY a "aaaaaaaaaa">'
        + entities
        + b']><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>name</t></is></c></row>'
        b'<row r="2"><c r="A2" t="inlineStr"><is><t>&i;</t></is></c></row>'
        b"</sheetData></worksheet>"
    )  # &i; would expand to 10^9 characters
    data = _xlsx_with({"xl/worksheets/sheet1.xml": sheet})
    check_upload("book.xlsx", data, settings)  # small on disk: the XML parser must stop it
    with pytest.raises(InvalidFileError):
        read_xlsx(data, settings)


def test_expat_limits_entity_amplification() -> None:
    import pyexpat

    assert pyexpat.version_info >= (2, 4, 1)  # amplification limits (billion laughs)


def test_formulas_are_never_evaluated(settings: Settings) -> None:
    import xlsxwriter

    buffer = io.BytesIO()
    workbook = xlsxwriter.Workbook(buffer, {"in_memory": True})
    sheet = workbook.add_worksheet()
    sheet.write_row(0, 0, ["cached", "uncached", "text"])
    sheet.write_formula(1, 0, "=1+1", None, 2)  # Excel saved the result 2
    sheet.write_formula(1, 1, '=WEBSERVICE("http://example.com")', None, "")
    sheet.write(1, 2, "=HYPERLINK(1)")  # xlsxwriter writes strings starting = as formulas
    workbook.close()
    raw = read_xlsx(buffer.getvalue(), settings)
    row = raw.frame.iloc[0].tolist()
    assert row[0] == 2  # the cached value, not a recalculation
    assert row[1] in (None, "")  # no value was cached: never computed


def test_invisible_characters_and_long_headers(settings: Settings) -> None:
    names = column_names(["revenue", "revenue\u200b", "\u202ecsv", "h" * 40_000])
    assert names.names[:3] == ["revenue", "revenue_2", "csv"]
    assert len(names.source_names[3]) == 200
    assert safe_filename("report\u202excsl.csv") == "reportxcsl.csv"


def _sheet_with_blank_runs(runs: list[int]) -> bytes:
    import xlsxwriter

    buffer = io.BytesIO()
    workbook = xlsxwriter.Workbook(buffer, {"in_memory": True})
    sheet = workbook.add_worksheet()
    fmt = workbook.add_format({"bold": True})
    sheet.write_row(0, 0, ["a", "b"])
    row = 1
    for run in runs:
        sheet.write_row(row, 0, ["x", 1])
        row += 1
        for _ in range(run):
            sheet.write_blank(row, 0, None, fmt)  # a formatted, empty cell
            row += 1
    workbook.close()
    return buffer.getvalue()


@pytest.mark.slow
def test_long_blank_run_ends_the_data(settings: Settings) -> None:
    data = _sheet_with_blank_runs([0, 0, 10_500])
    assert len(read_xlsx(data, settings).frame) == 3


@pytest.mark.slow
def test_too_many_blank_rows_in_total_are_refused(settings: Settings) -> None:
    data = _sheet_with_blank_runs([9_000] * 6)
    with pytest.raises(InvalidFileError, match="empty rows"):
        read_xlsx(data, settings)


def test_overflowing_sum_is_null_not_zero(settings: Settings) -> None:
    profile = csv_profile("v\n1e308\n1e308\n", settings)
    assert column(profile, "v").numeric.sum is None


# ----- upload checks: pinned before the step 3.4 refactor of _check_xlsx -----


def _zip_of(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return out.getvalue()


_VALID_PARTS = {"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<workbook/>"}


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"not a zip at all", "not a valid .xlsx"),
        (_zip_of({"xl/workbook.xml": b"<workbook/>"}), "not a valid .xlsx"),
        (_zip_of({"[Content_Types].xml": b"<Types/>"}), "not a valid .xlsx"),
        (_zip_of({"[Content_Types].xml": b"", "xl/workbook.xml": b"x"}), "not a valid .xlsx"),
        (_zip_of({**_VALID_PARTS, "xl/VBAProject.bin": b"\x00"}), "Macro-enabled"),
        (
            _zip_of({"[Content_Types].xml": b"<x MacroEnabled/>", "xl/workbook.xml": b"x"}),
            "Macro-enabled",
        ),
        (
            _zip_of({**{f"p{i}": b"" for i in range(10_001)}, **_VALID_PARTS}),
            "too many parts",
        ),
        (  # size limits are checked before the workbook part and macros
            _zip_of({"xl/styles.xml": b" " * (5 * 1024 * 1024 + 1), "xl/vbaProject.bin": b""}),
            "too much text",
        ),
    ],
)
def test_xlsx_archive_checks(data: bytes, message: str, settings: Settings) -> None:
    with pytest.raises(InvalidFileError, match=message):
        check_upload("book.xlsx", data, settings)


def test_minimal_valid_archive_passes_the_upload_check(settings: Settings) -> None:
    kind = check_upload("Book.XLSX", _zip_of(_VALID_PARTS), settings)
    assert (kind.file_type, kind.extension) == ("xlsx", "xlsx")


def test_csv_with_many_control_characters_is_not_text(settings: Settings) -> None:
    with pytest.raises(InvalidFileError, match="not a text CSV"):
        check_upload("data.csv", b"a,b\n" + b"\x01" * 50 + b"x" * 100, settings)


# ----- type inference: pinned before the step 3.4 refactor of infer_column -----


def test_boolean_column_keeps_missing_values_as_na() -> None:
    from app.profiling.types import infer_column

    column = infer_column("flag", pd.Series([" TRUE", None, "false", ""], dtype=object))
    assert column.inferred_type == "boolean"
    assert str(column.values.dtype) == "boolean"
    assert column.values.tolist()[0] is True
    assert column.values.tolist()[2] is False
    assert column.values.isna().tolist() == [False, True, False, True]
