"""Requests and responses of the data-preparation routes (PRD 10.8, 11.6): cleaning and
enrichment steps.

A step names its operation; the API runs the steps of one request in a fixed order
(merge_category_variants, trim_and_normalise_text, convert_to_numeric, parse_dates,
remove_exact_duplicates, fill_missing, drop_rows_with_missing, then the enrichment steps
add_date_parts, add_calendar_features, add_net_sales, add_unit_price, add_gross_margin and
add_value_bands) whatever order they are sent in.
"""

from __future__ import annotations

import math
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

MAX_STEPS = 40
MAX_MERGES = 200  # in one request, over all merge steps
MAX_STEP_COLUMNS = 100
MAX_NAME = 200
MAX_FROM_VALUE = 200  # an exact stored spelling (not trimmed)
MAX_CONSTANT = 200  # a fill_missing constant, after cleaning

FillMethod = Literal["lookup", "median", "mode", "zero", "constant"]
DateOrder = Literal["day_first", "month_first"]
NetSalesDefinition = Literal["subtract_discount", "already_net"]
MarginBasis = Literal["net_sales", "revenue"]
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


class FillMissing(BaseModel):
    """Fill a column's empty cells. lookup copies the value other rows with the same
    key_column value agree on (at least two rows, one value); the other methods invent a
    value: median or zero (numbers), mode (the most frequent value), constant (value)."""

    operation: Literal["fill_missing"]
    column: ColumnName
    method: FillMethod
    key_column: ColumnName | None = None  # lookup only
    value: Annotated[str, Field(min_length=1, max_length=2 * MAX_CONSTANT)] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> FillMissing:
        if (self.method == "lookup") != (self.key_column is not None):
            raise ValueError("key_column is required for lookup and only for lookup")
        if self.key_column == self.column:
            raise ValueError("a column cannot be looked up from itself")
        if (self.method == "constant") != (self.value is not None):
            raise ValueError("value is required for constant and only for constant")
        if self.value is not None:
            cleaned = plain_text(self.value)
            if cleaned is None:
                raise ValueError("the value must not be empty")
            if len(cleaned) > MAX_CONSTANT:
                raise ValueError(f"the value may have at most {MAX_CONSTANT} characters")
            self.value = cleaned
        return self


class DropRowsWithMissing(BaseModel):
    """Drop the rows where any of the selected columns is empty."""

    operation: Literal["drop_rows_with_missing"]
    columns: ColumnList

    _names = field_validator("columns")(_unique)


class ParseDates(BaseModel):
    """Read a text column as dates. order says how to read d/m values such as 03/04/2026; it
    is required when the values do not prove it. Values that cannot be read become empty and
    are counted."""

    operation: Literal["parse_dates"]
    column: ColumnName
    order: DateOrder | None = None


class AddDateParts(BaseModel):
    """Add year, quarter, month, week (ISO), day_of_week and is_weekend, read from the
    dataset's date column (column). Rows without a date get empty values."""

    operation: Literal["add_date_parts"]
    column: ColumnName


class AddCalendarFeatures(BaseModel):
    """Add is_public_holiday, holiday_name, is_holiday_week and (for countries with temperate
    seasons) season, read from the dataset's date column (column), for the country and region
    of the business profile. Rows without a date get empty values."""

    operation: Literal["add_calendar_features"]
    column: ColumnName


class AddNetSales(BaseModel):
    """Add net_sales from the revenue column (column): revenue − discount_column
    (definition "subtract_discount") or the revenue itself ("already_net"). The user chooses
    the definition; a suggestion leaves it null and the step is refused until it is chosen.
    Discounts are read as line totals (the amount for the whole row)."""

    operation: Literal["add_net_sales"]
    column: ColumnName
    discount_column: ColumnName | None = None  # subtract_discount only
    definition: NetSalesDefinition | None = None

    @model_validator(mode="after")
    def _consistent(self) -> AddNetSales:
        if self.definition == "subtract_discount" and self.discount_column is None:
            raise ValueError("discount_column is required to subtract the discount")
        if self.definition == "already_net" and self.discount_column is not None:
            raise ValueError("discount_column is only used to subtract the discount")
        if self.discount_column == self.column:
            raise ValueError("the discount column must differ from the revenue column")
        return self


class AddGrossMargin(BaseModel):
    """Add gross_profit = base − cost_column (an amount) and gross_margin_pct = gross_profit /
    base × 100 (the gross margin, a percentage), where the base is the net sales column made
    from the revenue column (column) or the revenue itself. Costs are read as line totals. For
    a group, the gross margin is total gross profit / total base, never the average of the row
    percentages."""

    operation: Literal["add_gross_margin"]
    column: ColumnName
    cost_column: ColumnName
    basis: MarginBasis = "net_sales"

    @model_validator(mode="after")
    def _consistent(self) -> AddGrossMargin:
        if self.cost_column == self.column:
            raise ValueError("the cost column must differ from the revenue column")
        return self


class AddUnitPrice(BaseModel):
    """Add unit_price_calc = revenue (column) / quantity_column, empty when the quantity is 0
    or the two have opposite signs."""

    operation: Literal["add_unit_price"]
    column: ColumnName
    quantity_column: ColumnName

    @model_validator(mode="after")
    def _consistent(self) -> AddUnitPrice:
        if self.quantity_column == self.column:
            raise ValueError("the quantity column must differ from the revenue column")
        return self


class AddValueBands(BaseModel):
    """Add "<column>_band": Low (up to and including the first limit), Medium (above it, up
    to and including the second) and High (above the second). limits null: three equal-sized
    groups; or the user's own two limits, in increasing order."""

    operation: Literal["add_value_bands"]
    column: ColumnName
    limits: Annotated[list[float], Field(min_length=2, max_length=2)] | None = None

    @field_validator("limits")
    @classmethod
    def _increasing(cls, value: list[float] | None) -> list[float] | None:
        if value is not None and not (
            math.isfinite(value[0]) and math.isfinite(value[1]) and value[0] < value[1]
        ):
            raise ValueError("the two limits must be finite numbers in increasing order")
        return value


PrepStep = Annotated[
    MergeCategoryVariants
    | TrimAndNormaliseText
    | ConvertToNumeric
    | RemoveExactDuplicates
    | FillMissing
    | DropRowsWithMissing
    | ParseDates
    | AddDateParts
    | AddCalendarFeatures
    | AddNetSales
    | AddGrossMargin
    | AddUnitPrice
    | AddValueBands,
    Field(discriminator="operation"),
]
EnrichStep = (
    AddDateParts | AddCalendarFeatures | AddNetSales | AddGrossMargin | AddUnitPrice | AddValueBands
)
ENRICH_STEPS = (
    AddDateParts,
    AddCalendarFeatures,
    AddNetSales,
    AddGrossMargin,
    AddUnitPrice,
    AddValueBands,
)
ENRICH_OPERATIONS = frozenset(
    {
        "add_date_parts",
        "add_calendar_features",
        "add_net_sales",
        "add_gross_margin",
        "add_unit_price",
        "add_value_bands",
    }
)
Operation = Literal[
    "merge_category_variants",
    "trim_and_normalise_text",
    "convert_to_numeric",
    "remove_exact_duplicates",
    "fill_missing",
    "drop_rows_with_missing",
    "parse_dates",
    "add_date_parts",
    "add_calendar_features",
    "add_net_sales",
    "add_gross_margin",
    "add_unit_price",
    "add_value_bands",
]
_PER_COLUMN = (MergeCategoryVariants, FillMissing, ParseDates, AddValueBands)


class PrepareRequest(BaseModel):
    """The steps to preview or apply on the version they were chosen for."""

    base_version_id: UUID
    steps: Annotated[list[PrepStep], Field(min_length=1, max_length=MAX_STEPS)]

    @model_validator(mode="after")
    def _one_step_each(self) -> PrepareRequest:
        keys = [(s.operation, s.column if isinstance(s, _PER_COLUMN) else None) for s in self.steps]
        if len(set(keys)) != len(keys):
            raise ValueError(
                "each operation may appear once (merge_category_variants, fill_missing, "
                "parse_dates and add_value_bands once per column)"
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


class FillCounts(BaseModel):
    """What a fill_missing step does to its column's empty cells."""

    filled_values: int = 0  # empty cells that get a value
    invented_values: int = 0  # of those, values the data does not state (not lookup)
    several_values: int = 0  # lookup: left empty, the key has several values
    single_row: int = 0  # lookup: left empty, only one row with a value (not enough evidence)
    no_value: int = 0  # lookup: left empty, no key or no row with a value for it
    fill_value: CellValue = None  # median, mode, zero, constant: the value written
    fill_display: str | None = None  # fill_value formatted for the business locale


class FillOption(BaseModel):
    """Another way to fill the same column, ready to send instead of the suggested step."""

    step: FillMissing
    fill: FillCounts


class DropCounts(BaseModel):
    """What a drop_rows_with_missing step removes of the main sales metric (the revenue
    column), measured after the fills of the same request; null fields when there is none or
    it is not numeric yet."""

    sales_column: str | None = None
    sales_removed: float | None = None
    sales_total: float | None = None
    sales_removed_display: str | None = None
    sales_share_display: str | None = None  # sales_removed as a percentage of sales_total


class DateReading(BaseModel):
    """A d/m value read both ways, for the user to choose the order."""

    value: str
    day_first: str  # ISO date read day first
    month_first: str  # ISO date read month first
    day_first_display: str | None = None  # the same, formatted for the business locale
    month_first_display: str | None = None


class DateCounts(BaseModel):
    """parse_dates: the order the values prove (null: the user must choose) and examples."""

    order_proven: DateOrder | None = None
    ambiguous_values: int = 0  # d/m values that read differently each way
    readings: list[DateReading] = Field(default_factory=list)  # at most 5
    failed_day_first: int = 0  # values that would become empty with each order
    failed_month_first: int = 0


BlockedReason = Literal[
    "no_date_column",
    "no_dated_rows",
    "country_missing",
    "country_unknown",
    "region_unknown",
    "too_many_columns",
    "too_many_cells",
    "dates_out_of_range",
    "no_revenue_column",
    "no_discount_column",
    "no_cost_column",
    "no_quantity_column",
    "no_net_sales",
    "too_few_values",
    "not_a_number_column",
]


class Blocked(BaseModel):
    """Why an enrichment step cannot be applied yet, and what the user must fix (in the
    business locale's language). Sending the step anyway is refused with the same message."""

    reason: BlockedReason
    message: str


class AddedColumn(BaseModel):
    """A column an enrichment step adds (or refreshes)."""

    name: str  # as stored
    output: str  # the operation's name for it ("month"); name differs when a file column had it
    renamed: bool = False  # a column of the file already uses output: never overwritten
    replaces: bool = False  # refreshes the step's own earlier column of that name
    role: str
    formula: str  # how it is computed, in English (also stored in derivation_json)


class HolidayDay(BaseModel):
    date: str  # ISO
    name: str  # as stored (English)
    date_display: str | None = None  # formatted for the business locale
    name_display: str | None = None  # in the business locale's language when the package has it


class HolidayChange(BaseModel):
    """A day flagged differently after re-deriving with another holidays package version."""

    date: str
    change: Literal["added", "removed", "renamed"]
    name: str | None = None  # the new name (the old one when removed)


class CalendarCounts(BaseModel):
    """add_calendar_features: the place and holidays used, read from the business profile."""

    country: str  # ISO alpha-2 code
    region: str | None = None  # the holidays package's subdivision code; null: national only
    country_name: str
    region_name: str | None = None
    national_only: bool = False
    season_added: bool = False
    holidays_version: str
    holidays: list[HolidayDay] = Field(default_factory=list)  # in the data's dates, at most 60
    holiday_count: int = 0  # all of them, even beyond the 60 listed
    notes: list[str] = Field(default_factory=list)  # in the business locale's language


class DerivedRefresh(BaseModel):
    """Derived columns re-computed after the other steps (so they never go stale), and those
    removed because their date column is gone or no longer holds dates."""

    columns: list[str] = Field(default_factory=list)
    rows_changed: int = 0
    removed: list[str] = Field(default_factory=list)
    holidays_version: str | None = None  # set when the package version changed
    holiday_changes: list[HolidayChange] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # in the business locale's language


class InputCount(BaseModel):
    column: str
    rows: int


class MoneyCounts(BaseModel):
    """add_net_sales, add_gross_margin, add_unit_price: the formula, the line-total assumption
    and what the inputs hold (rows whose result stays empty, values below zero, and so on).
    Texts are in the business locale's language."""

    formula: str  # as stored (English), with the column names
    formula_display: str  # in the business locale's language
    assumption: str | None = None  # discounts and costs are line totals, not per unit
    blank: list[InputCount] = Field(default_factory=list)  # empty inputs: empty result
    below_zero: list[InputCount] = Field(default_factory=list)
    zero_quantity: int = 0  # unit price left empty: quantity 0
    opposite_signs: int = 0  # unit price left empty: quantity and revenue of opposite signs
    larger_than_base: int = 0  # discount above the revenue, or cost above the gross profit's base
    negative_results: int = 0  # net sales or gross profits below zero
    empty_results: int = 0  # rows whose result stays empty
    notes: list[str] = Field(default_factory=list)  # each count above as a sentence


class BandRows(BaseModel):
    band: Literal["Low", "Medium", "High"]  # as stored
    label: str  # with its limits, in the business locale ("Low (up to $51.49)")
    rows: int


class BandCounts(BaseModel):
    """add_value_bands: the limits used and the rows in each band."""

    method: Literal["equal", "own"]
    limits: list[float]  # [a, b]: Low <= a < Medium <= b < High
    limits_display: list[str]
    bands: list[BandRows]  # Low, Medium, High
    empty_rows: int = 0  # rows without a value: no band
    notes: list[str] = Field(default_factory=list)


class StepRequirement(BaseModel):
    """Another step this one needs, ticked in the same request (or already applied): the
    margin on net sales needs the net sales step with a definition chosen."""

    operation: Operation
    column: str | None = None


class StepChoice(BaseModel):
    step: PrepStep
    money: MoneyCounts | None = None


class SuggestedStep(BaseModel):
    """A step the data suggests, ready to send back in PrepareRequest.steps."""

    step: PrepStep
    group: Literal["clean", "enrich"] = "clean"  # the Clean or the Enrich tab
    selected: bool  # ticked by default
    blocked: Blocked | None = None  # enrich only: cannot be applied until this is fixed
    rows: int  # rows the step would change or remove on its own
    failed_values: int = 0  # values that would become empty (convert_to_numeric, parse_dates)
    other_currency: int = 0  # of those, values in another currency
    merges: list[MergeSuggestion] = Field(default_factory=list)  # one line per merged spelling
    fill: FillCounts | None = None  # fill_missing
    fill_options: list[FillOption] = Field(default_factory=list)  # fill_missing alternatives
    drop: DropCounts | None = None  # drop_rows_with_missing
    dates: DateCounts | None = None  # parse_dates
    added_columns: list[AddedColumn] = Field(default_factory=list)  # enrichment steps
    calendar: CalendarCounts | None = None  # add_calendar_features
    money: MoneyCounts | None = None  # add_net_sales, add_gross_margin, add_unit_price
    bands: BandCounts | None = None  # add_value_bands
    # Ready alternatives to send instead of step (the two net sales definitions; the margin
    # on revenue instead of net sales), each with its own counts.
    choices: list[StepChoice] = Field(default_factory=list)
    # Steps that must be ticked (with their choice made) for this one to be applied; the
    # server refuses it otherwise.
    requires: list[StepRequirement] = Field(default_factory=list)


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
    fill: FillCounts | None = None  # fill_missing
    drop: DropCounts | None = None  # drop_rows_with_missing
    added_columns: list[AddedColumn] = Field(default_factory=list)  # enrichment steps
    calendar: CalendarCounts | None = None  # add_calendar_features
    money: MoneyCounts | None = None  # add_net_sales, add_gross_margin, add_unit_price
    bands: BandCounts | None = None  # add_value_bands


class TypeChange(BaseModel):
    column: str
    before: str
    after: str


class PreparePreviewResponse(BaseModel):
    dataset_id: UUID
    base_version_id: UUID
    base_version_no: int
    # The number the new version is expected to get (highest + 1, not always base + 1 after a
    # switch to an earlier version, TD-077); the number in the apply answer is the final one.
    next_version_no: int
    rows_before: int
    rows_after: int
    failed_values: int  # all steps: values that will become empty
    steps: list[StepEffect]
    type_changes: list[TypeChange]
    warnings_before: int
    warnings_after: int
    warnings: list[QualityWarning]  # of the result
    derived: DerivedRefresh | None = None  # earlier derived columns re-computed or removed


class PrepareApplyResponse(BaseModel):
    dataset_id: UUID
    version_id: UUID
    version_no: int
    parent_version_id: UUID
    steps: list[StepEffect]  # without examples
    profile: DatasetProfile
    columns: list[DatasetColumn]
    derived: DerivedRefresh | None = None
