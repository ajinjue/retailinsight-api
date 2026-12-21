"""Requests and responses of the data-preparation routes (PRD 10.8, 11.6): cleaning steps.

A step names its operation; the API runs the steps of one request in a fixed order
(merge_category_variants, trim_and_normalise_text, convert_to_numeric, remove_exact_duplicates)
whatever order they are sent in.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.datasets import (
    CellValue,
    DatasetColumn,
    DatasetProfile,
    QualityWarning,
    plain_text,
)

MAX_STEPS = 20
MAX_MERGES = 200  # in one request, over all merge steps
MAX_STEP_COLUMNS = 100
MAX_NAME = 200
MAX_FROM_VALUE = 200  # an exact stored spelling (not trimmed)

ColumnName = Annotated[str, Field(min_length=1, max_length=MAX_NAME)]
ColumnList = Annotated[list[ColumnName], Field(min_length=1, max_length=MAX_STEP_COLUMNS)]


def _unique(names: list[str] | None) -> list[str] | None:
    if names is not None and len(set(names)) != len(names):
        raise ValueError("each column may appear only once")
    return names


class CategoryMerge(BaseModel):
    from_value: Annotated[str, Field(min_length=1, max_length=MAX_FROM_VALUE)]
    to_value: Annotated[str, Field(min_length=1, max_length=MAX_NAME)]

    @field_validator("to_value")
    @classmethod
    def _clean(cls, value: str) -> str:
        cleaned = plain_text(value)
        if cleaned is None:
            raise ValueError("the new name must not be empty")
        return cleaned


class MergeCategoryVariants(BaseModel):
    """Replace exact spellings of a text column by the chosen name."""

    operation: Literal["merge_category_variants"]
    column: ColumnName
    mapping: Annotated[list[CategoryMerge], Field(min_length=1, max_length=MAX_MERGES)]

    @model_validator(mode="after")
    def _consistent(self) -> MergeCategoryVariants:
        sources = [m.from_value for m in self.mapping]
        if len(set(sources)) != len(sources):
            raise ValueError("each spelling may be merged only once")
        if any(m.from_value == m.to_value for m in self.mapping):
            raise ValueError("a spelling cannot be merged into itself")
        if set(sources) & {m.to_value for m in self.mapping}:
            raise ValueError("a merged spelling cannot also be a new name")
        return self


class TrimAndNormaliseText(BaseModel):
    """Trim spaces, collapse repeated spaces and optionally change case in text columns."""

    operation: Literal["trim_and_normalise_text"]
    columns: ColumnList
    case: Literal["keep", "lower", "upper", "title"] = "keep"

    _names = field_validator("columns")(_unique)


class ConvertToNumeric(BaseModel):
    """Read text columns as numbers: the business currency's marks, thousands separators,
    decimal commas and accounting negatives "(12.00)" are understood; a value in another
    currency or one that is not a number becomes empty and is counted."""

    operation: Literal["convert_to_numeric"]
    columns: ColumnList

    _names = field_validator("columns")(_unique)


class RemoveExactDuplicates(BaseModel):
    """Drop rows identical to an earlier row in every column (columns null) or in the selected
    columns; the first row is kept."""

    operation: Literal["remove_exact_duplicates"]
    columns: ColumnList | None = None

    _names = field_validator("columns")(_unique)


PrepStep = Annotated[
    MergeCategoryVariants | TrimAndNormaliseText | ConvertToNumeric | RemoveExactDuplicates,
    Field(discriminator="operation"),
]
Operation = Literal[
    "merge_category_variants",
    "trim_and_normalise_text",
    "convert_to_numeric",
    "remove_exact_duplicates",
]


class PrepareRequest(BaseModel):
    """The steps to preview or apply on the version they were chosen for."""

    base_version_id: UUID
    steps: Annotated[list[PrepStep], Field(min_length=1, max_length=MAX_STEPS)]

    @model_validator(mode="after")
    def _one_step_each(self) -> PrepareRequest:
        keys = [
            (s.operation, s.column if isinstance(s, MergeCategoryVariants) else None)
            for s in self.steps
        ]
        if len(set(keys)) != len(keys):
            raise ValueError(
                "each operation may appear once (merge_category_variants once per column)"
            )
        merges = sum(len(s.mapping) for s in self.steps if isinstance(s, MergeCategoryVariants))
        if merges > MAX_MERGES:
            raise ValueError(f"at most {MAX_MERGES} merges in one request")
        return self


# ----- responses -----


class MergeSuggestion(BaseModel):
    from_value: str
    to_value: str
    rows: int


class SuggestedStep(BaseModel):
    """A step the data suggests, ready to send back in PrepareRequest.steps."""

    step: PrepStep
    selected: bool  # ticked by default
    rows: int  # rows the step would change or remove on its own
    failed_values: int = 0  # values that would become empty (convert_to_numeric)
    other_currency: int = 0  # of those, values in another currency
    merges: list[MergeSuggestion] = Field(default_factory=list)  # one line per merged spelling


class SuggestionsResponse(BaseModel):
    dataset_id: UUID
    version_id: UUID
    version_no: int
    steps: list[SuggestedStep]


class ExampleRow(BaseModel):
    row_number: int  # 1-based row of the version the steps start from
    before: list[CellValue]  # in StepEffect.example_columns order
    after: list[CellValue] | None  # None: the row is removed
    duplicate_of: int | None = None  # remove_exact_duplicates: the row it repeats


class StepEffect(BaseModel):
    operation: Operation
    columns: list[str]  # the columns the step reads (all of them for a full-row duplicate)
    rows_changed: int  # rows with at least one changed cell
    cells_changed: int
    rows_removed: int = 0
    failed_values: int = 0  # values that became empty
    other_currency: int = 0  # of those, values in another currency
    example_columns: list[str] = Field(default_factory=list)
    examples: list[ExampleRow] = Field(default_factory=list)  # at most 5, failures first


class TypeChange(BaseModel):
    column: str
    before: str
    after: str


class PreparePreviewResponse(BaseModel):
    dataset_id: UUID
    base_version_id: UUID
    base_version_no: int
    rows_before: int
    rows_after: int
    failed_values: int  # all steps: values that will become empty
    steps: list[StepEffect]
    type_changes: list[TypeChange]
    warnings_before: int
    warnings_after: int
    warnings: list[QualityWarning]  # of the result


class PrepareApplyResponse(BaseModel):
    dataset_id: UUID
    version_id: UUID
    version_no: int
    parent_version_id: UUID
    steps: list[StepEffect]  # without examples
    profile: DatasetProfile
    columns: list[DatasetColumn]
