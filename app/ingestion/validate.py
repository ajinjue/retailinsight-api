"""File checks before parsing: allowlisted extension, size, magic bytes and XLSX safety.

The extension decides which reader runs and which extension the stored copy gets; the content
must then match it (a renamed binary is rejected). XLSX files are checked as zip archives before
openpyxl opens them: macro-enabled workbooks and archives that expand beyond 100 MB are refused.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from typing import Literal

from app.config import Settings
from app.errors import FileTooLargeError, InvalidFileError
from app.ingestion.filenames import extension_of
from app.storage.paths import StoredExtension

FileType = Literal["csv", "xlsx"]

MB = 1024 * 1024
MAX_XLSX_UNCOMPRESSED = 100 * MB
MAX_XLSX_MEMBERS = 10_000
# openpyxl loads these parts whole (even in read-only mode) before the first row is read, so
# each gets its own uncompressed cap on top of the 100 MB total (worksheets are streamed).
MAX_XLSX_PART = {"xl/sharedstrings.xml": 20 * MB, "xl/styles.xml": 5 * MB}
_TEXT_SAMPLE = 64 * 1024
# Share of control characters (other than tab, CR, LF, FF) that marks a file as binary.
_MAX_CONTROL_SHARE = 0.01
_ZIP_MAGIC = b"PK\x03\x04"

_ALLOWED: dict[str, tuple[FileType, StoredExtension]] = {
    "csv": ("csv", "csv"),
    "tsv": ("csv", "tsv"),
    "xlsx": ("xlsx", "xlsx"),
}
_MACRO_EXTENSIONS = frozenset({"xlsm", "xltm", "xlsb", "xlam"})


@dataclass(frozen=True)
class UploadKind:
    file_type: FileType
    extension: StoredExtension


def _kind_from_name(filename: str | None) -> UploadKind:
    extension = extension_of(filename)
    if extension in _MACRO_EXTENSIONS:
        raise InvalidFileError("Macro-enabled spreadsheets are not accepted.")
    if extension == "xls":
        raise InvalidFileError("Old Excel files (.xls) are not supported. Save it as .xlsx.")
    if extension not in _ALLOWED:
        raise InvalidFileError("Only .csv, .tsv and .xlsx files are accepted.")
    file_type, stored = _ALLOWED[extension]
    return UploadKind(file_type, stored)


def _check_size(kind: UploadKind, size: int, settings: Settings) -> None:
    if size == 0:
        raise InvalidFileError("The file is empty.")
    limit_mb = settings.max_csv_mb if kind.file_type == "csv" else settings.max_xlsx_mb
    if size > limit_mb * MB:
        kind_label = "CSV" if kind.file_type == "csv" else "Excel"
        raise FileTooLargeError(f"{kind_label} files can be at most {limit_mb} MB.")


def _check_text(data: bytes) -> None:
    sample = data[:_TEXT_SAMPLE]
    if b"\x00" in sample or sample.startswith(_ZIP_MAGIC):
        raise InvalidFileError("This file is not a text CSV file.")
    controls = sum(1 for byte in sample if byte < 32 and byte not in (9, 10, 12, 13))
    if controls > len(sample) * _MAX_CONTROL_SHARE:
        raise InvalidFileError("This file is not a text CSV file.")


_NOT_XLSX = "This file is not a valid .xlsx workbook."


def _read_archive(data: bytes) -> tuple[list[zipfile.ZipInfo], bytes]:
    """The archive's members and the first MB of [Content_Types].xml (empty if absent)."""
    if not data.startswith(_ZIP_MAGIC) or not zipfile.is_zipfile(io.BytesIO(data)):
        raise InvalidFileError(_NOT_XLSX)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            names = {info.filename for info in members}
            content_types = (
                archive.read("[Content_Types].xml")[:MB] if "[Content_Types].xml" in names else b""
            )
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, KeyError) as exc:
        raise InvalidFileError(_NOT_XLSX) from exc
    return members, content_types


def _check_expansion(members: list[zipfile.ZipInfo]) -> None:
    if len(members) > MAX_XLSX_MEMBERS:
        raise InvalidFileError("This workbook has too many parts to be read safely.")
    if sum(info.file_size for info in members) > MAX_XLSX_UNCOMPRESSED:
        raise InvalidFileError("This workbook expands to more than 100 MB and cannot be read.")
    for info in members:
        limit = MAX_XLSX_PART.get(info.filename.lower())
        if limit is not None and info.file_size > limit:
            raise InvalidFileError("This workbook has too much text to be read safely.")


def _check_xlsx(data: bytes) -> None:
    members, content_types = _read_archive(data)
    _check_expansion(members)
    names = {info.filename for info in members}
    if not content_types or "xl/workbook.xml" not in names:
        raise InvalidFileError(_NOT_XLSX)
    if any(name.lower().endswith("vbaproject.bin") for name in names) or (
        b"macroenabled" in content_types.lower()
    ):
        raise InvalidFileError("Macro-enabled spreadsheets are not accepted.")


def check_upload(filename: str | None, data: bytes, settings: Settings) -> UploadKind:
    """Raise InvalidFileError (400) or FileTooLargeError (413), or return the upload's kind."""
    kind = _kind_from_name(filename)
    _check_size(kind, len(data), settings)
    if kind.file_type == "csv":
        _check_text(data)
    else:
        _check_xlsx(data)
    return kind
