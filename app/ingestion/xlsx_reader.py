"""XLSX parsing from memory with openpyxl in read-only mode.

Formulas are never evaluated: data_only=True returns the values Excel cached when it saved the
file (a formula without a cached value reads as empty). External links are not loaded. Only the
first worksheet is read, and reading stops one row after the allowed number of rows.
"""

from __future__ import annotations

import io
import zipfile
import zlib
from collections.abc import Iterator
from typing import Any
from xml.etree.ElementTree import ParseError

import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.config import Settings
from app.errors import InvalidFileError
from app.ingestion.headers import column_names
from app.ingestion.table import RawTable, ReadLimits, SourceInfo

# A run of this many empty rows ends the data (Excel often formats rows far below the table),
# and no sheet may make the reader walk more than this many empty rows in total.
END_AFTER_BLANK_ROWS = 10_000
MAX_BLANK_ROWS = 50_000
# validate.check_upload refuses encrypted, non-deflate (unknown-method) and corrupt members
# first; the zlib and EOF errors are kept so anything it misses is still a 400. RuntimeError is
# not caught: it would hide real bugs (encrypted parts are refused up front).
_READ_ERRORS = (
    InvalidFileException,
    zipfile.BadZipFile,
    KeyError,
    ParseError,
    OSError,
    ValueError,
    zlib.error,
    EOFError,
)


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _header_text(value: Any) -> str:
    return "" if value is None else str(value)


def _data_rows(rows: Iterator[tuple[Any, ...]], width: int, limit: int) -> list[list[Any]]:
    out: list[list[Any]] = []
    blank_run = blank_total = 0
    for line, row in enumerate(rows, start=2):
        if all(_blank(value) for value in row):
            blank_run += 1
            blank_total += 1
            if blank_run >= END_AFTER_BLANK_ROWS:
                break
            if blank_total > MAX_BLANK_ROWS:
                raise InvalidFileError("The worksheet has too many empty rows.")
            continue
        blank_run = 0
        if any(not _blank(value) for value in row[width:]):
            raise InvalidFileError(f"Row {line} has more values than the header row.")
        cells = list(row[:width])
        cells.extend([None] * (width - len(cells)))
        out.append(cells)
        if len(out) >= limit:
            break
    return out


def read_xlsx(data: bytes, settings: Settings) -> RawTable:
    try:
        workbook = load_workbook(
            io.BytesIO(data), read_only=True, data_only=True, keep_links=False, keep_vba=False
        )
    except _READ_ERRORS as exc:
        raise InvalidFileError("This file is not a valid .xlsx workbook.") from exc
    try:
        if not workbook.worksheets:
            raise InvalidFileError("The workbook has no worksheets.")
        sheet = workbook.worksheets[0]
        sheet.reset_dimensions()  # recorded dimensions can be wrong; read the real rows
        rows: Iterator[tuple[Any, ...]] = sheet.iter_rows(values_only=True)
        header_row = next(rows, None)
        if header_row is None or all(_blank(v) for v in header_row):
            raise InvalidFileError("The first worksheet is empty.")
        header = list(header_row)
        while header and _blank(header[-1]):
            header.pop()
        limits = ReadLimits.for_columns(settings, len(header))
        body = _data_rows(rows, len(header), limits.rows_to_read)
    except _READ_ERRORS as exc:
        raise InvalidFileError("This workbook could not be read.") from exc
    finally:
        workbook.close()
    limits.check(len(body), len(header))
    names = column_names([_header_text(value) for value in header])
    frame = pd.DataFrame(body, columns=pd.Index(names.names), dtype=object)
    return RawTable(frame, names, SourceInfo("xlsx"))
