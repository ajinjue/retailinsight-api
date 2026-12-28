"""Dataset upload, profile, preview and column models (PRD FR-05 to FR-11)."""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ColumnRole = Literal[
    "date",
    "revenue",
    "net_revenue",
    "quantity",
    "unit_price",
    "discount",
    "cost",
    "profit",
    "margin",
    "product",
    "category",
    "channel",
    "location",
    "attribute",
    "identifier",
    "other",
]
# A suggested role below this confidence must be confirmed by the user before analyses rely on
# it (PRD FR-11). The only definition: profiling and the repositories both import it.
CONFIRM_BELOW = 0.8

InferredType = Literal["integer", "decimal", "boolean", "date", "datetime", "category", "string"]
Suggestion = Literal[
    "remove_exact_duplicates",
    "drop_rows_with_missing",
    "fill_missing",
    "trim_and_normalise_text",
    "merge_category_variants",
    "parse_dates",
    "convert_to_numeric",
]
WarningCode = Literal[
    "high_missing",
    "duplicate_rows",
    "mixed_types",
    "unparseable_dates",
    "mixed_date_formats",
    "negative_values",
    "category_variants",
    "renamed_columns",
    "decimal_comma",
    "non_finite_values",
    "ambiguous_date_order",
]
# A cell value as JSON: NaN and infinite values are always null.
CellValue = str | int | float | bool | None


class QualityWarning(BaseModel):
    code: WarningCode
    severity: Literal["info", "warning"]
    column: str | None = None
    message: str
    count: int | None = None
    # Data values the warning is about (for example the spelling variants), at most 20.
    values: list[str] = []
    suggestion: Suggestion | None = None


class NumericSummary(BaseModel):
    count: int
    mean: float | None
    median: float | None
    min: float | None
    max: float | None
    std: float | None
    sum: float | None


class TopValue(BaseModel):
    value: CellValue
    count: int


class CategoricalSummary(BaseModel):
    unique_count: int
    top_values: list[TopValue]


class DateRange(BaseModel):
    min: str
    max: str


class ColumnProfile(BaseModel):
    position: int
    name: str
    source_name: str
    inferred_type: InferredType
    count: int
    null_count: int
    null_pct: float
    distinct_count: int
    numeric: NumericSummary | None = None
    categorical: CategoricalSummary | None = None
    date_range: DateRange | None = None
    sample_values: list[CellValue] = []
    suggested_role: ColumnRole
    role_confidence: float = Field(ge=0, le=1)
    needs_confirmation: bool


class SourceDetails(BaseModel):
    file_type: Literal["csv", "xlsx"]
    encoding: str | None = None
    delimiter: str | None = None


class DatasetProfile(BaseModel):
    row_count: int
    column_count: int
    duplicate_rows: int
    duplicate_pct: float
    source: SourceDetails
    columns: list[ColumnProfile]
    warnings: list[QualityWarning]


class DatasetColumn(BaseModel):
    """A column of a version (the current one, unless said otherwise) with its suggested and
    confirmed role; roles, descriptions and units belong to each version (TD-077)."""

    position: int
    column_name: str
    source_name: str | None
    inferred_type: str
    suggested_role: ColumnRole | None
    role_confidence: float | None
    needs_confirmation: bool
    confirmed_role: ColumnRole | None
    description: str | None
    unit: str | None
    # Added by an enrichment step: its formula and inputs (operation, output, source, formula,
    # and for calendar features the country, region, holidays version and hemisphere).
    is_derived: bool = False
    derivation: dict[str, Any] | None = None


class DatasetUploadResponse(BaseModel):
    dataset_id: UUID
    version_id: UUID
    name: str
    original_filename: str
    file_type: Literal["csv", "xlsx"]
    status: Literal["ready"]
    created_at: datetime
    profile: DatasetProfile
    columns: list[DatasetColumn]


class PreviewColumn(BaseModel):
    name: str
    inferred_type: str


class PreviewResponse(BaseModel):
    dataset_id: UUID
    version_id: UUID
    version_no: int  # the current version (1 = as uploaded; not always the newest, TD-077)
    row_count: int
    columns: list[PreviewColumn]
    # At most 50 rows of raw values (not display strings), in column order.
    rows: list[list[CellValue]]


class ProfileResponse(BaseModel):
    dataset_id: UUID
    version_id: UUID
    version_no: int  # the current version (1 = as uploaded; not always the newest, TD-077)
    profile: DatasetProfile
    columns: list[DatasetColumn]


def plain_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = "".join(ch for ch in value if unicodedata.category(ch) not in ("Cc", "Cf"))
    text = text.strip()
    return text or None


class ColumnUpdate(BaseModel):
    """Fields left out stay unchanged; null clears a field."""

    column_name: Annotated[str, Field(min_length=1, max_length=200)]
    confirmed_role: ColumnRole | None = None
    description: Annotated[str | None, Field(max_length=500)] = None
    unit: Annotated[str | None, Field(max_length=40)] = None

    @field_validator("description", "unit")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        return plain_text(value)


# The most column edits one PATCH may carry; app/api/datasets.py sizes its body cap from it.
MAX_COLUMN_UPDATES = 100


class ColumnsUpdateRequest(BaseModel):
    columns: Annotated[list[ColumnUpdate], Field(min_length=1, max_length=MAX_COLUMN_UPDATES)]

    @model_validator(mode="after")
    def _unique_names(self) -> ColumnsUpdateRequest:
        names = [c.column_name for c in self.columns]
        if len(set(names)) != len(names):
            raise ValueError("each column may appear only once")
        return self


class SwitchVersionRequest(BaseModel):
    """Make an earlier (or later) ready version of the dataset its current version (TD-077)."""

    model_config = ConfigDict(extra="forbid")

    current_version_id: UUID  # the version to make current
    expected_version_id: UUID  # the current version the user was looking at


class ColumnsUpdateResponse(BaseModel):
    dataset_id: UUID
    version_id: UUID
    columns: list[DatasetColumn]
