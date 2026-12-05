"""CSV and TSV parsing from memory: encoding, delimiter and limits detected while reading.

Encodings are tried in the order UTF-8 with BOM, UTF-8, Windows-1252 (Excel on Windows) and
Latin-1. The delimiter is the one of comma, semicolon and tab that splits the first lines into a
consistent number of fields. Cells are read as text (typing happens in app/profiling); CRLF and
LF line endings and quoted multi-line fields are accepted.
"""

from __future__ import annotations

import codecs
import csv
import io
import re

import pandas as pd

from app.config import Settings
from app.errors import InvalidFileError
from app.ingestion.headers import column_names
from app.ingestion.table import RawTable, ReadLimits, SourceInfo

ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
DELIMITERS = (",", ";", "\t")
_SNIFF_CHARS = 64 * 1024
_SNIFF_RECORDS = 50
_FIELDS_IN_LINE = re.compile(r"Expected \d+ fields in line (\d+)")


def decode(data: bytes) -> tuple[str, str]:
    """The text and the first encoding that decodes every byte ("utf-8" when there is no BOM)."""
    for encoding in ENCODINGS:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if encoding == "utf-8-sig" and not data.startswith(codecs.BOM_UTF8):
            encoding = "utf-8"
        return text, encoding
    raise InvalidFileError("The file's text encoding could not be read.")  # pragma: no cover


def _records(sample: str, delimiter: str) -> list[list[str]]:
    reader = csv.reader(io.StringIO(sample), delimiter=delimiter)
    records: list[list[str]] = []
    try:
        for record in reader:
            if record:
                records.append(record)
            if len(records) >= _SNIFF_RECORDS:
                break
    except csv.Error:
        return []
    return records


def detect_delimiter(text: str) -> str:
    sample = text[:_SNIFF_CHARS]
    if len(text) > _SNIFF_CHARS and "\n" in sample:
        sample = sample[: sample.rfind("\n")]  # whole lines only
    best, best_score = ",", (0.0, 0)
    for delimiter in DELIMITERS:
        records = _records(sample, delimiter)
        if not records or len(records[0]) < 2:
            continue
        width = len(records[0])
        consistency = sum(len(r) == width for r in records) / len(records)
        score = (consistency, width)
        if score > best_score:
            best, best_score = delimiter, score
    return best


def _header(text: str, delimiter: str) -> list[str]:
    reader = csv.reader(io.StringIO(text[: 4 * _SNIFF_CHARS]), delimiter=delimiter)
    try:
        for record in reader:
            if record:
                return record
    except csv.Error as exc:
        raise InvalidFileError("The header row could not be read.") from exc
    raise InvalidFileError("The file is empty.")


def _read(text: str, delimiter: str, rows: int, width: int) -> pd.DataFrame:
    try:
        return pd.read_csv(
            io.StringIO(text),
            sep=delimiter,
            header=0,
            names=list(range(width)),
            index_col=False,
            dtype=str,
            keep_default_na=False,
            na_filter=False,
            nrows=rows,
            engine="c",
            on_bad_lines="error",
            skip_blank_lines=True,
        )
    except pd.errors.EmptyDataError:
        return pd.DataFrame(columns=range(width), dtype=object)
    except pd.errors.ParserError as exc:
        match = _FIELDS_IN_LINE.search(str(exc))
        where = f"Line {match.group(1)}" if match else "A row"
        raise InvalidFileError(f"{where} has more values than the header row.") from exc


def read_csv(data: bytes, settings: Settings) -> RawTable:
    text, encoding = decode(data)
    if not text.strip():
        raise InvalidFileError("The file is empty.")
    delimiter = detect_delimiter(text)
    headers = _header(text, delimiter)
    limits = ReadLimits.for_columns(settings, len(headers))
    frame = _read(text, delimiter, limits.rows_to_read, len(headers))
    limits.check(len(frame), len(headers))
    names = column_names(headers)
    frame = frame.astype(object).where(frame.notna(), None)
    frame.columns = pd.Index(names.names)
    frame = frame.reset_index(drop=True)
    return RawTable(frame, names, SourceInfo("csv", encoding, delimiter))
