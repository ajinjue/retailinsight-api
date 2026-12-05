"""The parsed upload before typing: one object column per header, plus where it came from."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.config import Settings
from app.errors import FileTooLargeError, InvalidFileError
from app.ingestion.headers import ColumnNames
from app.ingestion.validate import FileType


@dataclass(frozen=True)
class SourceInfo:
    file_type: FileType
    encoding: str | None = None
    delimiter: str | None = None


@dataclass(frozen=True)
class RawTable:
    # Object columns named by ColumnNames.names; missing cells are None. CSV cells are strings;
    # XLSX cells keep openpyxl's types (str, int, float, bool, datetime, ...).
    frame: pd.DataFrame
    columns: ColumnNames
    source: SourceInfo


@dataclass(frozen=True)
class ReadLimits:
    """How many data rows to read, so an over-limit file is detected without reading it all."""

    max_rows: int
    max_cells: int
    rows_to_read: int  # one more than allowed, to detect overflow

    @classmethod
    def for_columns(cls, settings: Settings, column_count: int) -> ReadLimits:
        if column_count > settings.max_columns:
            raise InvalidFileError(
                f"The file has {column_count} columns; the limit is {settings.max_columns}."
            )
        allowed = min(settings.max_rows, settings.max_cells // max(column_count, 1))
        return cls(settings.max_rows, settings.max_cells, allowed + 1)

    def check(self, data_rows: int, column_count: int) -> None:
        if data_rows == 0:
            raise InvalidFileError("The file has a header but no data rows.")
        if data_rows > self.max_rows:
            raise FileTooLargeError(f"The file has more than {self.max_rows:,} rows.")
        if data_rows * column_count > self.max_cells:
            raise InvalidFileError(
                f"The file has too many cells (rows x columns); the limit is {self.max_cells:,}."
            )
