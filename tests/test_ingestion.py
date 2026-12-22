"""Parsing and profiling known answers (PRD FR-05, FR-09 to FR-11).

The expected values come from scripts/generate_data.py (tests/fixtures/expected_profile_*.json),
computed independently with exact fractions. Every platform variant in tests/fixtures/uploads/
must give the same profile as the clean file.
"""

from __future__ import annotations

import csv
import io
import json
import struct
import warnings
import zipfile
import zlib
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
from app.ingestion.validate import MB, check_upload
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


@pytest.mark.parametrize(
    ("text", "order", "first"),
    [
        ("d\n03/04/2026\n05/06/2026\n07/07/2026\n", "month/day", "2026-03-04"),
        ("d;x\n03/04/2026;1\n05/06/2026;2\n07/07/2026;3\n", "day/month", "2026-04-03"),
    ],
)
def test_a_guessed_slash_order_is_reported_not_changed(
    text: str, order: str, first: str, settings: Settings
) -> None:
    profile = csv_profile(text, settings)
    assert column(profile, "d").inferred_type == "date"
    assert column(profile, "d").date_range.min == first  # parsing is unchanged
    warning = next(w for w in profile.warnings if w.code == "ambiguous_date_order")
    assert (warning.column, warning.count, warning.suggestion) == ("d", 2, None)  # 07/07: both
    assert warning.message == (
        f"2 dates like 03/04/2026 could be day/month or month/day; they were read as {order}, "
        "based on the file format. Check that they look right."
    )


@pytest.mark.parametrize(
    "values",
    [
        ["13/01/2025", "02/03/2025"],  # 13 proves day first
        ["01/13/2025", "02/03/2025"],  # 13 proves month first
        ["2025-01-02", "2025-03-04"],  # no slash dates
        ["07/07/2025", "08/08/2025"],  # the same either way
    ],
)
def test_no_order_warning_when_the_values_settle_it(values: list[str], settings: Settings) -> None:
    profile = csv_profile("d\n" + "\n".join(values) + "\n", settings)
    assert all(w.code != "ambiguous_date_order" for w in profile.warnings)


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


def test_generated_names_never_take_a_real_header() -> None:
    assert column_names(["a", "a", "a_2"]).names == ["a", "a_3", "a_2"]
    assert column_names(["", "column_1", "A", "a", "a_2"]).names == [
        "column_1_2",
        "column_1",
        "A",
        "a_3",
        "a_2",
    ]


# Names chosen to collide with generated suffixes and column_N names.
_COLLIDING = st.sampled_from(["a", "A", "a_2", "a_3", " a ", "column_1", "column_2", "", " "])


@given(st.lists(_COLLIDING, min_size=1, max_size=12))
def test_every_real_header_keeps_its_name_at_its_first_occurrence(headers: list[str]) -> None:
    names = column_names(headers).names
    assert len({name.casefold() for name in names}) == len(names)
    seen: set[str] = set()
    for position, header in enumerate(headers):
        real = header.strip()
        if real and real.casefold() not in seen:
            seen.add(real.casefold())
            assert names[position] == real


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


# ----- zip bombs and lying archives (Phase 3 readiness review H1 and its security review) -----

_LOCAL_FIELDS = {
    "flags": (6, "<H"),
    "method": (8, "<H"),
    "crc": (14, "<I"),
    "csize": (18, "<I"),
    "size": (22, "<I"),
}
_CENTRAL_FIELDS = {
    "flags": (8, "<H"),
    "method": (10, "<H"),
    "crc": (16, "<I"),
    "csize": (20, "<I"),
    "size": (24, "<I"),
    "offset": (42, "<I"),
}


def _patch_member(data: bytes, name: str, **fields: int) -> bytes:
    """Rewrite header fields of member `name` in both its local and central records."""
    patched = bytearray(data)
    for signature, name_at, layout in (
        (b"PK\x03\x04", 26, _LOCAL_FIELDS),
        (b"PK\x01\x02", 28, _CENTRAL_FIELDS),
    ):
        at = patched.find(signature)
        while at != -1:
            name_len = struct.unpack_from("<H", patched, at + name_at)[0]
            start = at + name_at + (4 if signature == b"PK\x03\x04" else 18)
            if patched[start : start + name_len] == name.encode():
                for field, value in fields.items():
                    offset, fmt = layout[field]
                    struct.pack_into(fmt, patched, at + offset, value)
            at = patched.find(signature, at + 4)
    return bytes(patched)


def _no_decompression(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("zipfile decompressed a member")

    monkeypatch.setattr(zipfile.ZipFile, "open", fail)
    monkeypatch.setattr(zipfile.ZipFile, "read", fail)


_BIG_TYPES = b"<Types>" + b" " * 2 * MB + b"</Types>"


def test_content_types_bomb_is_refused_before_any_member_is_decompressed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    bomb = _zip_of({**_VALID_PARTS, "[Content_Types].xml": _BIG_TYPES})
    assert len(bomb) < 64 * 1024  # 2 MB of XML deflates to a few kB
    _no_decompression(monkeypatch)
    with pytest.raises(InvalidFileError, match="too much text"):
        check_upload("book.xlsx", bomb, settings)


@pytest.mark.parametrize("name", ["[Content_Types].xml", "xl/workbook.xml", "docProps/core.xml"])
def test_member_that_lies_about_its_size_with_a_matching_crc_is_refused(
    name: str, settings: Settings
) -> None:
    # The declared size and CRC describe only the first bytes; the stream inflates to 2 MB.
    # zipfile would accept it (it truncates to the declared size), and openpyxl would then
    # inflate the whole stream when it reads the part.
    head = b"<Types/>" if name == "[Content_Types].xml" else b"<x/>"
    parts = {**_VALID_PARTS, "docProps/core.xml": b"<x/>", name: head + b" " * 2 * MB}
    liar = _patch_member(_zip_of(parts), name, size=len(head), crc=zlib.crc32(head))
    with zipfile.ZipFile(io.BytesIO(liar)) as archive:
        assert archive.getinfo(name).file_size == len(head)
        with archive.open(name) as part:
            assert part.read() == head  # zipfile alone does not notice
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", liar, settings)


def test_member_that_claims_more_than_it_holds_is_refused(settings: Settings) -> None:
    data = _zip_of(_VALID_PARTS)
    liar = _patch_member(data, "xl/workbook.xml", size=len(b"<workbook/>") + 1)
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", liar, settings)


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_members_compressed_other_than_deflate_are_refused_unopened(
    method: int, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", b"<Types/>", compress_type=method)
        archive.writestr("xl/workbook.xml", b"<workbook/>")
    _no_decompression(monkeypatch)
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", out.getvalue(), settings)


@pytest.mark.parametrize("flags", [0x01, 0x20, 0x40])
def test_encrypted_or_patched_members_are_refused(flags: int, settings: Settings) -> None:
    data = _patch_member(_zip_of(_VALID_PARTS), "xl/workbook.xml", flags=flags)
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", data, settings)


def test_unknown_compression_method_is_refused(settings: Settings) -> None:
    data = _patch_member(_zip_of(_VALID_PARTS), "xl/workbook.xml", method=99)
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", data, settings)


@pytest.mark.parametrize("garbage", [b"\xff" * 8, b"\x00" * 8])
def test_corrupt_deflate_data_is_invalid_not_a_crash(garbage: bytes, settings: Settings) -> None:
    content = b"<workbook>" + b"w" * 200 + b"</workbook>"
    data = bytearray(_zip_of({**_VALID_PARTS, "xl/workbook.xml": content}))
    at = data.find(b"PK\x03\x04")
    while data[at + 30 : at + 30 + 15] != b"xl/workbook.xml":
        at = data.find(b"PK\x03\x04", at + 4)
    start = at + 30 + 15 + struct.unpack_from("<H", data, at + 28)[0]
    data[start : start + len(garbage)] = garbage
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", bytes(data), settings)


@pytest.mark.parametrize(
    ("part", "content_type"),
    [
        (
            "/xl/s.xml",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml",
        ),
        ("/xl/st.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"),
        (
            "/xl/wb.xml",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        ),
    ],
)
def test_parts_loaded_whole_must_have_their_standard_names(
    part: str, content_type: str, settings: Settings
) -> None:
    # openpyxl finds these parts through [Content_Types].xml, so a renamed shared-strings part
    # would escape its 20 MB cap.
    types = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f'<Override PartName="{part}" ContentType="{content_type}"/></Types>'
    ).encode()
    data = _zip_of({**_VALID_PARTS, "[Content_Types].xml": types, part.lstrip("/"): b"<x/>"})
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", data, settings)


def test_content_types_that_are_not_xml_are_refused(settings: Settings) -> None:
    data = _zip_of({**_VALID_PARTS, "[Content_Types].xml": b"<Types>"})
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", data, settings)


def test_every_duplicate_or_case_variant_entry_is_capped(settings: Settings) -> None:
    out = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)  # zipfile warns about the duplicate name
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", _BIG_TYPES)  # zipfile would return the last
            archive.writestr("[Content_Types].xml", b"<Types/>")
            archive.writestr("xl/workbook.xml", b"<workbook/>")
    with pytest.raises(InvalidFileError, match="too much text"):
        check_upload("book.xlsx", out.getvalue(), settings)
    variant = _zip_of({**_VALID_PARTS, "[CONTENT_TYPES].XML": _BIG_TYPES})
    with pytest.raises(InvalidFileError, match="too much text"):
        check_upload("book.xlsx", variant, settings)


def test_content_types_at_the_limit_passes(settings: Settings) -> None:
    content_types = b"<Types" + b" " * (MB - 8) + b"/>"
    assert len(content_types) == MB
    data = _zip_of({**_VALID_PARTS, "[Content_Types].xml": content_types})
    assert check_upload("book.xlsx", data, settings).file_type == "xlsx"


def test_entries_sharing_compressed_bytes_are_refused(settings: Settings) -> None:
    # Thousands of directory entries pointing at the same bytes would multiply the inflate work.
    parts = {**_VALID_PARTS, "docProps/a.xml": b"<x/>", "docProps/b.xml": b"<x/>"}
    data = _zip_of(parts)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        offset_a = archive.getinfo("docProps/a.xml").header_offset
    # b's entry now points at a's identical bytes: same size and CRC, so only sharing betrays it.
    same_offset = _central_only(data, "docProps/b.xml", offset=offset_a)
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", same_offset, settings)
    overlapping = _central_only(data, "[Content_Types].xml", csize=len(data) // 2)
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", overlapping, settings)


def _central_only(data: bytes, name: str, **fields: int) -> bytes:
    """Rewrite fields of member `name` in the central directory only."""
    patched = bytearray(data)
    at = patched.find(b"PK")
    while at != -1:
        name_len = struct.unpack_from("<H", patched, at + 28)[0]
        if patched[at + 46 : at + 46 + name_len] == name.encode():
            for field, value in fields.items():
                offset, fmt = _CENTRAL_FIELDS[field]
                struct.pack_into(fmt, patched, at + offset, value)
        at = patched.find(b"PK", at + 4)
    return bytes(patched)


_RELS_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_STRICT_SHEET = "http://purl.oclc.org/ooxml/officeDocument/relationships/worksheet"
_Rel = tuple[str, str] | tuple[str, str, str]  # (kind or full type URI, target[, target mode])


def _workbook_rels(*relationships: _Rel) -> bytes:
    body = ""
    for i, rel in enumerate(relationships, start=1):
        kind, target = rel[0], rel[1]
        uri = kind if "://" in kind else f"{_RELS_NS}/{kind}"
        mode = f' TargetMode="{rel[2]}"' if len(rel) == 3 else ""
        body += f'<Relationship Id="rId{i}" Type="{uri}" Target="{target}"{mode}/>'
    return (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{body}</Relationships>"
    ).encode()


_BIG_PART = b"<a>" + b" " * (5 * MB) + b"</a>"


def _with_big_part(name: str, *relationships: _Rel, **extra: bytes) -> bytes:
    return _zip_of(
        {
            **_VALID_PARTS,
            "xl/_rels/workbook.xml.rels": _workbook_rels(*relationships),
            name: _BIG_PART,
            **extra,
        }
    )


@pytest.mark.parametrize("sheet_type", ["worksheet", _STRICT_SHEET])
def test_declared_worksheets_are_streamed_so_not_capped(
    sheet_type: str, settings: Settings
) -> None:
    data = _with_big_part("xl/worksheets/sheet1.xml", (sheet_type, "worksheets/sheet1.xml"))
    assert check_upload("book.xlsx", data, settings).file_type == "xlsx"


def test_parts_read_whole_are_capped(settings: Settings) -> None:
    big_core = _zip_of({**_VALID_PARTS, "docProps/core.xml": _BIG_PART})
    with pytest.raises(InvalidFileError, match="too much text"):
        check_upload("book.xlsx", big_core, settings)


_SHEET1 = ("worksheet", "worksheets/sheet1.xml")
_CHARTSHEET_RELS = _workbook_rels(("drawing", "../worksheets/sheet1.xml"))


@pytest.mark.parametrize(
    ("big", "relationships", "extra"),
    [
        # openpyxl parses a chartsheet whole, whatever its path
        ("xl/worksheets/sheet1.xml", (("chartsheet", "worksheets/sheet1.xml"),), {}),
        ("xl/worksheets/sheet1.xml", (_SHEET1, ("chartsheet", "/xl/worksheets/sheet1.xml")), {}),
        # not declared at all
        ("xl/worksheets/sheet1.xml", (("worksheet", "worksheets/sheet2.xml"),), {}),
        # parts openpyxl reads whole by fixed name, declared as worksheets
        ("docProps/core.xml", (("worksheet", "/docProps/core.xml"),), {}),
        ("xl/theme/theme1.xml", (("worksheet", "theme/theme1.xml"),), {}),
        (
            "xl/worksheets/_rels/sheet1.xml.rels",
            (("worksheet", "worksheets/_rels/sheet1.xml.rels"),),
            {},
        ),
        # openpyxl spots chartsheets with a substring test on the type
        (
            "xl/worksheets/sheet1.xml",
            (("http://x/chartsheet/relationships/worksheet", "worksheets/sheet1.xml"),),
            {},
        ),
        # openpyxl uses an external target as written
        (
            "xl/worksheets/sheet1.xml",
            (_SHEET1, ("chartsheet", "xl/worksheets/sheet1.xml", "External")),
            {},
        ),
        # a chartsheet's drawing pointing at the worksheet would be parsed whole
        (
            "xl/worksheets/sheet1.xml",
            (_SHEET1, ("chartsheet", "chartsheets/sheet1.xml")),
            {
                "xl/chartsheets/sheet1.xml": b"<chartsheet/>",
                "xl/chartsheets/_rels/sheet1.xml.rels": _CHARTSHEET_RELS,
            },
        ),
    ],
)
def test_a_large_part_not_plainly_a_worksheet_is_capped(
    big: str, relationships: tuple[_Rel, ...], extra: dict[str, bytes], settings: Settings
) -> None:
    with pytest.raises(InvalidFileError, match="too much text"):
        check_upload("book.xlsx", _with_big_part(big, *relationships, **extra), settings)


def test_empty_deflated_part_without_data_is_accepted(settings: Settings) -> None:
    data = _zip_of({**_VALID_PARTS, "docProps/empty.xml": b""})
    data = _patch_member(data, "docProps/empty.xml", csize=0)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.read("docProps/empty.xml") == b""
    assert check_upload("book.xlsx", data, settings).file_type == "xlsx"


def test_stored_members_are_checked_too(settings: Settings) -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        for name, content in _VALID_PARTS.items():
            archive.writestr(name, content)
    assert check_upload("book.xlsx", out.getvalue(), settings).file_type == "xlsx"
    liar = _patch_member(out.getvalue(), "xl/workbook.xml", size=3)
    with pytest.raises(InvalidFileError, match="not a valid .xlsx"):
        check_upload("book.xlsx", liar, settings)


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


# ----- numbers with commas (TD-024) and exact whole numbers (TD-025) -----

FORMATS = ["csv", "tsv", "semicolon", "xlsx"]


def _upload(kind: str, name: str, values: list[object]) -> bytes:
    """A two-column file in the given format; XLSX cells keep their Python type (str = text)."""
    if kind == "xlsx":
        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["row", name])
        for number, value in enumerate(values, start=1):
            sheet.append([number, value])
        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()
    out = io.StringIO()
    delimiter = {"csv": ",", "tsv": "\t", "semicolon": ";"}[kind]
    writer = csv.writer(out, delimiter=delimiter, lineterminator="\n")
    writer.writerow(["row", name])
    writer.writerows([number, value] for number, value in enumerate(values, start=1))
    return out.getvalue().encode("utf-8")


def _typed(kind: str, name: str, values: list[object], settings: Settings) -> tuple[Any, Any]:
    data = _upload(kind, name, values)
    raw = read_xlsx(data, settings) if kind == "xlsx" else read_csv(data, settings)
    profiled = profile_table(raw)
    return column(profiled.profile, name), profiled


@pytest.mark.parametrize(
    ("kind", "numbers", "reading"),
    [
        ("csv", [1234, 2345, 12500], "thousands separators"),
        ("tsv", [1234, 2345, 12500], "thousands separators"),
        ("xlsx", [1234, 2345, 12500], "thousands separators"),
        ("semicolon", [1.234, 2.345, 12.5], "a decimal comma"),
    ],
)
def test_ambiguous_commas_are_read_by_the_source(
    kind: str, numbers: list[float], reading: str, settings: Settings
) -> None:
    amount, profiled = _typed(kind, "amount", ["1,234", "2,345", "12,500"], settings)
    assert amount.inferred_type == ("decimal" if kind == "semicolon" else "integer")
    assert list(profiled.frame["amount"]) == numbers
    warning = next(w for w in profiled.profile.warnings if w.column == "amount")
    assert (warning.code, warning.severity, warning.suggestion) == (
        "decimal_comma",
        "info",
        "convert_to_numeric",
    )
    assert warning.count == 3
    assert reading in warning.message


@pytest.mark.parametrize("kind", FORMATS)
def test_ambiguous_commas_with_whole_numbers_follow_the_source(
    kind: str, settings: Settings
) -> None:
    _, profiled = _typed(kind, "amount", ["1,234", "12"], settings)
    expected_values = [1.234, 12.0] if kind == "semicolon" else [1234, 12]
    assert list(profiled.frame["amount"]) == expected_values


@pytest.mark.parametrize("kind", FORMATS)
@pytest.mark.parametrize(
    ("values", "inferred", "numbers"),
    [
        (["1,234", "12,345,678", "99"], "integer", [1234, 12345678, 99]),
        (["1,234", "2,500.75", "3"], "decimal", [1234.0, 2500.75, 3.0]),
    ],
)
def test_thousands_separators_are_read_as_thousands(
    kind: str, values: list[str], inferred: str, numbers: list[float], settings: Settings
) -> None:
    amount, profiled = _typed(kind, "amount", values, settings)
    assert amount.inferred_type == inferred
    assert list(profiled.frame["amount"]) == numbers
    assert not any(w.column == "amount" for w in profiled.profile.warnings)


@pytest.mark.parametrize("kind", FORMATS)
def test_decimal_commas_are_read_when_one_value_settles_it(kind: str, settings: Settings) -> None:
    # "12,5" can only be a decimal comma, so "1,234" in the same column is 1.234.
    amount, profiled = _typed(kind, "amount", ["12,5", "1,234", "7"], settings)
    assert amount.inferred_type == "decimal"
    assert list(profiled.frame["amount"]) == [12.5, 1.234, 7.0]
    warning = next(w for w in profiled.profile.warnings if w.column == "amount")
    assert (warning.code, warning.severity) == ("decimal_comma", "info")


@pytest.mark.parametrize("kind", FORMATS)
def test_conflicting_comma_readings_stay_text(kind: str, settings: Settings) -> None:
    amount, profiled = _typed(kind, "amount", ["1,234.50", "12,5"], settings)
    assert amount.inferred_type in ("category", "string")
    warning = next(w for w in profiled.profile.warnings if w.column == "amount")
    assert (warning.code, warning.suggestion) == ("decimal_comma", "convert_to_numeric")


@pytest.mark.parametrize("kind", ["csv", "tsv", "xlsx"])
def test_whole_numbers_up_to_15_digits_are_exact_integers(kind: str, settings: Settings) -> None:
    biggest = 10**15 - 1  # the largest 15-digit number; float would still hold it exactly
    values: list[object] = [biggest, biggest - 1, -5]
    if kind != "xlsx":
        values = [str(v) for v in values]
    units, profiled = _typed(kind, "units", values, settings)
    assert units.inferred_type == "integer"
    assert str(profiled.frame["units"].dtype) == "Int64"
    assert list(profiled.frame["units"]) == [biggest, biggest - 1, -5]


@pytest.mark.parametrize("kind", ["csv", "tsv", "xlsx"])
@pytest.mark.parametrize("first", [10**15, 2**53 - 1, 2**53, 2**53 + 1, 10**18 + 1, 2**64 + 1])
def test_integers_of_16_or_more_digits_stay_text_as_identifiers(
    kind: str, first: int, settings: Settings
) -> None:
    # Distinct as text, but some would merge as floats. XLSX cells are text here: openpyxl
    # writes numbers through float (see the next test for an exact XLSX number cell).
    values: list[object] = [str(first + i) for i in range(3)]
    order_id, profiled = _typed(kind, "order_id", values, settings)
    assert order_id.inferred_type == "string"
    assert order_id.distinct_count == 3
    assert list(profiled.frame["order_id"]) == [str(first + i) for i in range(3)]
    assert order_id.suggested_role == "identifier"


def test_long_integer_among_decimals_keeps_the_column_text(settings: Settings) -> None:
    profile = csv_profile("v\n1.5\n12345678901234567\n", settings)
    assert column(profile, "v").inferred_type in ("category", "string")


def test_exact_long_number_cell_in_xlsx_stays_text(settings: Settings) -> None:
    data = _upload("xlsx", "order_id", [111, 222])
    source = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            member = source.read(info)
            if info.filename == "xl/worksheets/sheet1.xml":
                member = member.replace(b"<v>111</v>", b"<v>9007199254740993</v>")
                member = member.replace(b"<v>222</v>", b"<v>9007199254740992</v>")
            target.writestr(info, member)
    raw = read_xlsx(out.getvalue(), settings)
    profiled = profile_table(raw)
    order_id = column(profiled.profile, "order_id")
    assert order_id.inferred_type == "string"
    assert list(profiled.frame["order_id"]) == ["9007199254740993", "9007199254740992"]


def test_xlsx_datetimes_with_some_midnight_values_read_as_one_format() -> None:
    """TD-030: midnight datetimes are no longer written as dates beside timed ones."""
    from datetime import datetime

    from app.profiling.types import as_text, infer_column

    raw = pd.Series([datetime(2026, 1, 1), datetime(2026, 1, 1, 10, 30), None], dtype=object)
    assert list(as_text(raw)) == ["2026-01-01 00:00:00", "2026-01-01 10:30:00", None]
    column = infer_column("ts", raw)
    assert column.inferred_type == "datetime"
    assert [w.code for w in column.warnings] == []


def test_xlsx_datetimes_all_at_midnight_stay_dates() -> None:
    from datetime import datetime

    from app.profiling.types import as_text, infer_column

    raw = pd.Series([datetime(2026, 1, 1), datetime(2026, 1, 2)], dtype=object)
    assert list(as_text(raw)) == ["2026-01-01", "2026-01-02"]
    assert infer_column("day", raw).inferred_type == "date"
