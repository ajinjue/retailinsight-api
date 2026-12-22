"""Type inference: turn each parsed column into typed values for Parquet and the profile.

Every cell is first seen as text (XLSX numbers and dates as their plain text form), so CSV and
XLSX files holding the same values get the same types. A column gets a typed representation
only when every non-empty value parses; partial matches stay text and raise a quality warning
with the cleaning step that fixes them (PRD 10.8).

Numbers with commas: clear evidence picks thousands separators ("1,234,567", "1,234.50") or
decimal commas ("12,5", "1.234,50"). A column that fits both (only "1,234"-like values and whole
numbers) is read by its source, decimal commas for a semicolon CSV and thousands otherwise, with
an info warning and a convert_to_numeric suggestion. Values that fit neither stay text (TD-024).
Whole numbers are parsed from their text, never through float; integers of 16
or more digits, and numbers with leading zeros, stay text so they can be identifiers (TD-025).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from functools import partial
from typing import Any

import numpy as np
import pandas as pd

from app.schemas.datasets import InferredType, QualityWarning

# pandas' standard missing-value spellings (plus the empty string).
NA_TOKENS = frozenset(
    {
        "",
        "#N/A",
        "#N/A N/A",
        "#NA",
        "-1.#IND",
        "-1.#QNAN",
        "-NaN",
        "-nan",
        "1.#IND",
        "1.#QNAN",
        "<NA>",
        "N/A",
        "NA",
        "NULL",
        "NaN",
        "None",
        "n/a",
        "nan",
        "null",
    }
)
PARTIAL_SHARE = 0.8
CATEGORY_MAX_UNIQUE = 50
CATEGORY_MAX_SHARE = 0.5

_INTEGER = r"[+-]?[0-9]+"
# At most 15 digits: always below 2**53, so exact in Int64 and in later float arithmetic.
_SAFE_INTEGER = r"[+-]?[0-9]{1,15}"
_LONG_INTEGER = r"[+-]?[0-9]{16,}"
_PLAIN_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
_DECIMAL_COMMA = r"[+-]?(?:[0-9]{1,3}(?:[. \u00a0\u202f][0-9]{3})+|[0-9]+),[0-9]+"
_THOUSANDS = r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?"
_LEADING_ZERO = r"[+-]?0[0-9]+"
DAY_MONTH = re.compile(r"\s*(\d{1,2})/(\d{1,2})/\d{4}")
EXACT_DAY_MONTH = re.compile(r"^\s*(\d{1,2})/(\d{1,2})/\d{4}\s*$")
_DATE_SAMPLE = 200

_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%b %d, %Y", "%d-%b-%Y", "%d %b %Y", "%B %d, %Y")
_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
)


@dataclass
class TypedColumn:
    inferred_type: InferredType
    values: pd.Series  # typed values; missing cells are None/NaN/NaT
    warnings: list[QualityWarning] = field(default_factory=list)
    numeric_text: bool = False  # text column whose values are mostly numbers


def _has_time(value: Any) -> bool:
    return isinstance(value, datetime) and (value.time() != time(0, 0) or value.tzinfo is not None)


def _datetime_text(value: datetime, with_time: bool) -> str:
    if not with_time and value.time() == time(0, 0) and value.tzinfo is None:
        return value.date().isoformat()
    return value.isoformat(sep=" ")


def _as_text(value: Any, with_time: bool = False) -> str | None:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return None if math.isnan(value) else repr(value)
    if isinstance(value, datetime):
        return _datetime_text(value, with_time)
    return value.isoformat() if isinstance(value, date | time) else str(value)


def as_text(raw: pd.Series) -> pd.Series:
    """Each cell as text, with every missing spelling as None (values are not trimmed).

    Datetimes are written as dates only when every datetime in the column is at midnight, so
    a column that mixes midnight and other times reads as one datetime format (TD-030).
    """
    if pd.api.types.infer_dtype(raw, skipna=True) in ("string", "empty"):
        text = raw.astype(object)  # CSV cells are text already
    else:
        with_time = any(_has_time(v) for v in raw.dropna())
        text = raw.map(partial(_as_text, with_time=with_time), na_action="ignore").astype(object)
    present = text.notna()
    is_null = ~present | text.where(present, "").str.strip().isin(NA_TOKENS)
    return text.where(~is_null, None)


def _numbers(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values, errors="coerce")


def _numeric_column(name: str, text: pd.Series, stripped: pd.Series) -> TypedColumn:
    if bool(stripped.str.fullmatch(_SAFE_INTEGER).all()):
        # Parsed exactly from the text (never through float); missing cells become <NA>.
        exact = pd.Series(pd.array([int(v) for v in stripped], dtype="Int64"), index=stripped.index)
        return TypedColumn("integer", exact.reindex(text.index))
    numbers = _numbers(stripped).astype(float)
    finite = np.isfinite(numbers)
    warnings: list[QualityWarning] = []
    non_finite = int((~finite).sum())
    if non_finite:
        numbers = numbers.where(finite)
        warnings.append(
            QualityWarning(
                code="non_finite_values",
                severity="warning",
                column=name,
                count=non_finite,
                message=f"{non_finite} infinite or out-of-range values were treated as missing.",
            )
        )
    full = pd.Series(np.nan, index=text.index, dtype=float)
    full.loc[numbers.index] = numbers
    return TypedColumn("decimal", full, warnings)


def _ambiguous_warning(name: str, count: int, reading: str) -> QualityWarning:
    return QualityWarning(
        code="decimal_comma",
        severity="info",
        column=name,
        count=count,
        message=(
            f"Values like 1,234 could use a decimal comma or a thousands separator; they were "
            f"read with {reading}, based on the file format. Convert the column if that is wrong."
        ),
        suggestion="convert_to_numeric",
    )


def _as_thousands(name: str, text: pd.Series, stripped: pd.Series) -> TypedColumn | None:
    ungrouped = stripped.str.replace(",", "", regex=False)
    if bool(ungrouped.str.fullmatch(_LONG_INTEGER).any()):
        return None
    return _numeric_column(name, text, ungrouped)


def _as_decimal_comma(name: str, text: pd.Series, stripped: pd.Series) -> TypedColumn:
    converted = stripped.str.replace(r"[. \u00a0\u202f]", "", regex=True).str.replace(",", ".")
    column = _numeric_column(name, text, converted)
    column.inferred_type = "decimal"
    column.values = column.values.astype(float)
    return column


def _comma_numbers(
    name: str, text: pd.Series, stripped: pd.Series, delimiter: str | None
) -> TypedColumn | None:
    """Numbers written with commas (TD-024).

    Clear evidence decides first: a "." or several comma groups ("12,345,678") mean thousands,
    a fraction that is not 3 digits ("12,5") means a decimal comma. A column that still fits
    both readings (only "1,234"-like values and whole numbers) is read by its source: a
    semicolon-delimited CSV as decimal commas, anything else as thousands, with an info
    warning naming the reading. Values that fit neither reading stay text.
    """
    if not bool(stripped.str.contains(",", regex=False).any()):
        return None
    comma = stripped.str.fullmatch(_DECIMAL_COMMA)
    decimal_comma = bool((comma | stripped.str.fullmatch(_INTEGER)).all())
    grouped = stripped.str.fullmatch(_THOUSANDS) | stripped.str.fullmatch(_PLAIN_NUMBER)
    thousands = bool(grouped.all())
    if decimal_comma and thousands:
        count = int(comma.sum())
        if delimiter == ";":
            column = _as_decimal_comma(name, text, stripped)
            column.warnings.append(_ambiguous_warning(name, count, "a decimal comma"))
            return column
        ungrouped = _as_thousands(name, text, stripped)
        if ungrouped is not None:
            ungrouped.warnings.append(_ambiguous_warning(name, count, "thousands separators"))
        return ungrouped
    if thousands:
        return _as_thousands(name, text, stripped)
    if not decimal_comma:
        return None
    column = _as_decimal_comma(name, text, stripped)
    column.warnings.append(
        QualityWarning(
            code="decimal_comma",
            severity="info",
            column=name,
            count=int(comma.sum()),
            message="Values with a decimal comma were read as numbers. Check that they look right.",
        )
    )
    return column


DAY_FIRST = "%d/%m/%Y"
MONTH_FIRST = "%m/%d/%Y"


@dataclass(frozen=True)
class SlashEvidence:
    """What the d/m/yyyy-shaped values say about their order: a first number above 12 proves
    day first, a second above 12 proves month first; values with both at most 12 and
    different (03/04/2026) fit either; equal ones (01/01/2026) read the same both ways."""

    shaped: int  # d/m/yyyy-shaped values
    day_first: bool
    month_first: bool
    ambiguous: int

    @property
    def any(self) -> bool:
        return self.shaped > 0

    @property
    def proven(self) -> str | None:
        """The order the values prove, if exactly one is proven."""
        if self.day_first != self.month_first:
            return DAY_FIRST if self.day_first else MONTH_FIRST
        return None

    @property
    def needs_choice(self) -> bool:
        """No single order is proven and some value reads differently each way (or both
        orders are proven)."""
        return self.proven is None and (self.ambiguous > 0 or self.day_first)

    @property
    def either_order(self) -> bool:
        """Every d/m value reads the same both ways (01/01/2026), so any order is exact."""
        return self.any and self.proven is None and not self.needs_choice


def slash_evidence(values: pd.Series) -> SlashEvidence:
    """Only values that are exactly d/m/yyyy count: no accepted format reads one with a time
    ("03/04/2026 10:00"), so such a value fails either way and asks for no choice."""
    parts = values.astype(str).str.extract(EXACT_DAY_MONTH).dropna()
    if parts.empty:
        return SlashEvidence(0, False, False, 0)
    first, second = parts[0].astype(int), parts[1].astype(int)
    either = (first <= 12) & (second <= 12) & (first != second)
    return SlashEvidence(
        len(parts), bool((first > 12).any()), bool((second > 12).any()), int(either.sum())
    )


def _slash_format(values: pd.Series, delimiter: str | None) -> str | None:
    evidence = slash_evidence(values)
    if not evidence.any:
        return None
    if evidence.day_first:
        return DAY_FIRST
    if evidence.month_first:
        return MONTH_FIRST
    return guessed_slash_format(delimiter)


def guessed_slash_format(delimiter: str | None) -> str:
    """The upload's guess when no value proves the order: day first in a semicolon file."""
    return DAY_FIRST if delimiter == ";" else MONTH_FIRST


def parse_dates(
    values: pd.Series, delimiter: str | None, slash: str | None = None
) -> tuple[pd.Series, set[str]]:
    """Timestamps for the values that match one of the accepted formats, and the formats used.
    slash is the d/m order to use; without it the values' evidence decides, else the file's
    delimiter (the upload's guess, reported by an ambiguous_date_order warning)."""
    result = pd.Series(pd.NaT, index=values.index, dtype="datetime64[us]")
    used: set[str] = set()
    formats = list(_DATE_FORMATS)
    slash = slash or _slash_format(values, delimiter)
    if slash:
        formats.append(slash)
    formats.extend(_DATETIME_FORMATS)
    for fmt in formats:
        pending = result.isna()
        if not bool(pending.any()):
            break
        parsed = pd.to_datetime(values[pending], format=fmt, errors="coerce")
        hits = parsed.notna()
        if bool(hits.any()):
            used.add(fmt)
            result.loc[parsed.index[hits]] = parsed[hits].astype("datetime64[us]")
    return result, used


def looks_like_dates(values: pd.Series, delimiter: str | None) -> bool:
    """A cheap first look: do most of the first values parse as dates?"""
    sample = values.head(_DATE_SAMPLE)
    parsed, _ = parse_dates(sample, delimiter)
    return bool(parsed.notna().mean() >= PARTIAL_SHARE)


def _date_column(name: str, text: pd.Series, parsed: pd.Series, formats: set[str]) -> TypedColumn:
    full = pd.Series(pd.NaT, index=text.index, dtype="datetime64[us]")
    full.loc[parsed.index] = parsed
    warnings: list[QualityWarning] = []
    if len(formats) > 1:
        warnings.append(
            QualityWarning(
                code="mixed_date_formats",
                severity="info",
                column=name,
                count=len(formats),
                message=f"Dates were written in {len(formats)} different formats; all were read.",
            )
        )
    has_time = bool((full.dropna().dt.normalize() != full.dropna()).any())
    if has_time or formats & set(_DATETIME_FORMATS):
        return TypedColumn("datetime", full, warnings)
    dates = full.map(lambda v: v.date(), na_action="ignore").astype(object)
    return TypedColumn("date", dates.where(full.notna(), None), warnings)


def _text_column(
    name: str, text: pd.Series, warning: QualityWarning | None, numeric_text: bool = False
) -> TypedColumn:
    present = text.dropna()
    unique = present.nunique()
    is_category = unique <= CATEGORY_MAX_UNIQUE and unique <= CATEGORY_MAX_SHARE * len(present)
    kind: InferredType = "category" if is_category else "string"
    return TypedColumn(kind, text, [warning] if warning else [], numeric_text)


def _partial_warning(
    name: str, stripped: pd.Series, delimiter: str | None
) -> tuple[QualityWarning | None, bool]:
    total = len(stripped)
    numeric = int(_numbers(stripped).notna().sum())
    if numeric < total and numeric >= PARTIAL_SHARE * total:
        bad = total - numeric
        return QualityWarning(
            code="mixed_types",
            severity="warning",
            column=name,
            count=bad,
            message=f"{bad} values are not plain numbers (for example currency symbols).",
            suggestion="convert_to_numeric",
        ), True
    with_commas = stripped.str.fullmatch(_DECIMAL_COMMA) | stripped.str.fullmatch(_THOUSANDS)
    if bool(with_commas.any()):
        return QualityWarning(
            code="decimal_comma",
            severity="warning",
            column=name,
            count=int(with_commas.sum()),
            message="Some values may use a decimal comma or a thousands separator.",
            suggestion="convert_to_numeric",
        ), True
    if looks_like_dates(stripped, delimiter):
        parsed, _ = parse_dates(stripped, delimiter)
        dated = int(parsed.notna().sum())
        if dated < total and dated >= PARTIAL_SHARE * total:
            bad = total - dated
            return QualityWarning(
                code="unparseable_dates",
                severity="warning",
                column=name,
                count=bad,
                message=f"{bad} values could not be read as dates.",
                suggestion="parse_dates",
            ), False
    return None, False


def _boolean_column(text: pd.Series, stripped: pd.Series) -> TypedColumn | None:
    """A nullable boolean column if every present value is true or false (any case)."""
    lowered = stripped.str.lower()
    if not bool(lowered.isin(("true", "false")).all()):
        return None
    flags = lowered.map({"true": True, "false": False})
    full = pd.Series(pd.NA, index=text.index, dtype="boolean")
    full.loc[flags.index] = flags.astype("boolean")
    return TypedColumn("boolean", full)


def _full_date_column(
    name: str, text: pd.Series, stripped: pd.Series, delimiter: str | None
) -> TypedColumn | None:
    """A date column if the values look like dates and every one of them parses."""
    if not looks_like_dates(stripped, delimiter):
        return None
    parsed, formats = parse_dates(stripped, delimiter)
    if not bool(parsed.notna().all()):
        return None
    column = _date_column(name, text, parsed, formats)
    evidence = slash_evidence(stripped)
    if evidence.ambiguous and not (evidence.day_first or evidence.month_first):
        column.warnings.append(_guessed_order_warning(name, evidence.ambiguous, delimiter))
    return column


def _guessed_order_warning(name: str, count: int, delimiter: str | None) -> QualityWarning:
    """The upload read dates like 03/04/2026 in an order no value proves (TD-079)."""
    order = "day/month" if guessed_slash_format(delimiter) == DAY_FIRST else "month/day"
    return QualityWarning(
        code="ambiguous_date_order",
        severity="warning",
        column=name,
        count=count,
        message=(
            f"{count} dates like 03/04/2026 could be day/month or month/day; they were read as "
            f"{order}, based on the file format. Check that they look right."
        ),
    )


def infer_column(name: str, raw: pd.Series, delimiter: str | None = None) -> TypedColumn:
    text = as_text(raw)
    stripped = text.dropna().str.strip()
    if stripped.empty:
        return TypedColumn("string", text)
    boolean = _boolean_column(text, stripped)
    if boolean is not None:
        return boolean
    # Leading zeros and integers of 16+ digits are codes or identifiers: never numbers.
    identifier_like = stripped.str.fullmatch(_LEADING_ZERO) | stripped.str.fullmatch(_LONG_INTEGER)
    if not bool(identifier_like.any()):
        if bool(_numbers(stripped).notna().all()):
            return _numeric_column(name, text, stripped)
        converted = _comma_numbers(name, text, stripped, delimiter)
        if converted is not None:
            return converted
    dates = _full_date_column(name, text, stripped, delimiter)
    if dates is not None:
        return dates
    warning, numeric_text = _partial_warning(name, stripped, delimiter)
    return _text_column(name, text, warning, numeric_text)
