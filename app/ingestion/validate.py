"""File checks before parsing: allowlisted extension, size, magic bytes and XLSX safety.

The extension decides which reader runs and which extension the stored copy gets; the content
must then match it (a renamed binary is rejected). XLSX files are checked as zip archives before
openpyxl opens them (app/ingestion/xlsx_archive.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.config import Settings
from app.errors import FileTooLargeError, InvalidFileError
from app.ingestion.filenames import extension_of
from app.ingestion.xlsx_archive import check_xlsx
from app.storage.paths import StoredExtension

FileType = Literal["csv", "xlsx"]

MB = 1024 * 1024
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


def check_upload(filename: str | None, data: bytes, settings: Settings) -> UploadKind:
    """Raise InvalidFileError (400) or FileTooLargeError (413), or return the upload's kind."""
    kind = _kind_from_name(filename)
    _check_size(kind, len(data), settings)
    if kind.file_type == "csv":
        _check_text(data)
    else:
        check_xlsx(data)
    return kind
