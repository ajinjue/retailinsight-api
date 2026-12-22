"""fill_missing, drop_rows_with_missing and parse_dates (PRD 10.8), on frames as stored.

The known answer for the messy demo file is computed with plain pandas from the clean demo
file, never through the app (PRD 15.3): after Clean (version 2), filling category and
product_name by product_id gives the clean demo's category totals.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from app.errors import InvalidParametersError
from app.frames.loader import read_parquet_frame
from app.ingestion.csv_reader import read_csv
from app.ingestion.pipeline import to_parquet
from app.preparation import missing
from app.preparation.runner import profile_result, run_steps, suggest_steps, validate_steps
from app.presentation.format import present
from app.presentation.table_export import shown_table, to_csv
from app.profiling import ProfiledTable, profile_table
from app.schemas.datasets import ColumnRole, DatasetProfile
from app.schemas.preparation import (
    MAX_STEPS,
    DropRowsWithMissing,
    FillMissing,
    MergeCategoryVariants,
    ParseDates,
    PrepareRequest,
    PrepStep,
    SuggestedStep,
)
from tests.analytics.helpers import call, dataset
from tests.conftest import make_settings
from tests.test_preparation import (
    CAD,
    SAMPLE,
    _apply_suggested,
    _clean_everything,
    _columns,
    _stored,
)


class Loaded:
    """A CSV as an upload stores it: the frame, its profile and its columns."""

    def __init__(self, text: str, roles: dict[str, ColumnRole] | None = None) -> None:
        self.profiled = profile_table(read_csv(text.encode("utf-8"), make_settings()))
        self.frame = read_parquet_frame(to_parquet(self.profiled))
        confirmed = roles or {}
        self.columns = [
            c.model_copy(update={"confirmed_role": confirmed.get(c.column_name)})
            for c in _columns(self.profiled)
        ]

    @property
    def profile(self) -> DatasetProfile:
        return self.profiled.profile

    def suggestions(self) -> list[SuggestedStep]:
        return suggest_steps(self.frame, self.profile, self.columns, CAD)

    def run(self, *steps: PrepStep) -> tuple[pd.DataFrame, Any]:
        validate_steps(list(steps), self.columns, self.frame)
        return run_steps(self.frame, list(steps), CAD, self.columns)


def listed(values: pd.Series) -> list[Any]:
    """Values with every missing value as None (stored text columns may hold NaN)."""
    return [None if pd.isna(v) else v for v in values]


def fill(column: str, method: str, **extra: Any) -> FillMissing:
    return FillMissing.model_validate(
        {"operation": "fill_missing", "column": column, "method": method, **extra}
    )


def parse(column: str, order: str | None = None) -> ParseDates:
    return ParseDates.model_validate({"operation": "parse_dates", "column": column, "order": order})


def drop(*columns: str) -> DropRowsWithMissing:
    return DropRowsWithMissing(operation="drop_rows_with_missing", columns=list(columns))


def of(suggested: list[SuggestedStep], operation: str, column: str) -> SuggestedStep | None:
    return next(
        (
            s
            for s in suggested
            if s.step.operation == operation and getattr(s.step, "column", None) == column
        ),
        None,
    )


# ----- the messy demo file: known answers -----


def _messy() -> ProfiledTable:
    return profile_table(read_csv((SAMPLE / "demo_retail_messy.csv").read_bytes(), make_settings()))


def _clean_demo() -> pd.DataFrame:
    return pd.read_csv(
        SAMPLE / "demo_retail_clean.csv", dtype={"transaction_id": str, "product_id": str}
    )


def _assert_clean_categories(frame: pd.DataFrame) -> None:
    clean = _clean_demo()
    expected = clean.groupby("category")["sales_amount"].sum().round(2).to_dict()
    assert frame["category"].isna().sum() == 0
    assert frame["product_name"].isna().sum() == 0
    got = frame.groupby("category")["sales_amount"].sum().round(2).to_dict()
    assert got == expected
    by_id = clean.set_index("transaction_id")
    for column in ("category", "product_name"):
        mine = frame.set_index("transaction_id")[column]
        assert (mine == by_id.loc[mine.index, column]).all(), column


def test_version_2_to_3_fills_199_categories_and_99_names_from_product_id() -> None:
    v2 = _clean_everything(_messy())
    frame, columns = _stored(v2), _columns(v2)
    assert (frame["category"].isna().sum(), frame["product_name"].isna().sum()) == (199, 99)
    suggested = suggest_steps(frame, v2.profile, columns, CAD)
    ticked = [s for s in suggested if s.selected]
    assert [(s.step.operation, getattr(s.step, "column", None)) for s in ticked] == [
        ("fill_missing", "product_name"),
        ("fill_missing", "category"),
    ]
    for s, filled in zip(ticked, (99, 199), strict=True):
        assert isinstance(s.step, FillMissing)
        assert (s.step.method, s.step.key_column) == ("lookup", "product_id")
        assert s.fill is not None
        assert (s.fill.filled_values, s.fill.invented_values) == (filled, 0)
        assert (s.fill.several_values, s.fill.single_row, s.fill.no_value) == (0, 0, 0)
    v3, effects = run_steps(frame, [s.step for s in ticked], CAD, columns)
    assert [e.fill.filled_values for e in effects] == [99, 199]
    assert len(v3) == len(frame) == 19_883
    _assert_clean_categories(v3)
    profiled = profile_result(v3, v2.profile)
    assert {c.name: c.null_count for c in profiled.profile.columns}["category"] == 0


def test_version_1_in_one_request_gives_the_same_answer_whatever_the_step_order() -> None:
    """Merges run before the lookup: on the raw upload 75 of 120 products have several
    category spellings, so a lookup before the merges would leave them empty."""
    v1 = _messy()
    frame, columns = _stored(v1), _columns(v1)
    found = missing.lookup(frame.drop_duplicates(), "category", "product_id")
    raw_conflicts = frame.drop_duplicates().dropna(subset=["category"])
    assert int((raw_conflicts.groupby("product_id")["category"].nunique() > 1).sum()) == 75
    assert found.several_values > 0
    result = _apply_suggested(v1)
    _assert_clean_categories(result.frame)
    suggested = suggest_steps(frame, v1.profile, columns, CAD)
    steps = [s.step for s in suggested if s.selected]
    backwards, _ = run_steps(frame, list(reversed(steps)), CAD, columns)
    pd.testing.assert_frame_equal(backwards, run_steps(frame, steps, CAD, columns)[0])


def test_the_drop_suggestion_for_undated_rows_counts_the_sales_it_removes() -> None:
    v2 = _clean_everything(_messy())
    frame, columns = _stored(v2), _columns(v2)
    suggested = suggest_steps(frame, v2.profile, columns, CAD)[-1]
    assert suggested.selected is False
    assert suggested.step == drop("transaction_date")
    assert suggested.rows == 60
    assert suggested.drop is not None
    assert suggested.drop.sales_column == "sales_amount"
    assert round(suggested.drop.sales_removed or 0, 2) == 8_386.03
    assert round(suggested.drop.sales_total or 0, 2) == 2_999_853.14


# ----- lookup: only from real evidence -----

PRODUCTS = "product_id,category,amount\nP1,Toys,1\nP1,Toys,2\nP1,,3\nP2,Food,4\nP2,,5\n,,6\n"


def test_a_key_needs_two_agreeing_rows() -> None:
    data = Loaded(PRODUCTS, {"product_id": "identifier"})
    result, effects = data.run(fill("category", "lookup", key_column="product_id"))
    assert listed(result["category"]) == ["Toys", "Toys", "Toys", "Food", None, None]
    counts = effects[0].fill
    assert (counts.filled_values, counts.single_row, counts.no_value) == (1, 1, 1)
    assert counts.several_values == 0
    suggested = of(data.suggestions(), "fill_missing", "category")
    assert suggested is not None and suggested.selected  # no key disagrees


def test_a_key_with_several_values_is_never_guessed() -> None:
    text = "product_id,category,n\nP1,Toys,1\nP1,Games,2\nP1,,3\nP2,Food,4\nP2,Food,5\nP2,,6\n"
    data = Loaded(text, {"product_id": "identifier"})
    result, effects = data.run(fill("category", "lookup", key_column="product_id"))
    assert listed(result["category"]) == ["Toys", "Games", None, "Food", "Food", "Food"]
    assert (effects[0].fill.filled_values, effects[0].fill.several_values) == (1, 1)
    suggested = of(data.suggestions(), "fill_missing", "category")
    assert suggested is not None
    assert suggested.selected is False
    assert isinstance(suggested.step, FillMissing) and suggested.step.method == "mode"
    lookup = next(o for o in suggested.fill_options if o.step.method == "lookup")
    assert (lookup.fill.filled_values, lookup.fill.several_values) == (1, 1)


def test_each_product_sold_once_suggests_and_fills_nothing() -> None:
    lines = ["product_id,category,amount"] + [
        f"P{i},{'Toys' if i % 2 else ''},{i}" for i in range(20)
    ]
    data = Loaded("\n".join(lines) + "\n", {"product_id": "identifier"})
    suggested = of(data.suggestions(), "fill_missing", "category")
    assert suggested is None or not any(
        s.step.method == "lookup" for s in [suggested, *suggested.fill_options]
    )
    assert suggested is None or suggested.selected is False
    result, effects = data.run(fill("category", "lookup", key_column="product_id"))
    assert effects[0].fill.filled_values == 0
    assert effects[0].fill.no_value == 10  # each blank row's product has no other row
    assert result["category"].isna().sum() == 10


# ----- invented values -----

NUMBERS = "id,qty,price,store,day\nA,1,1.5,Ottawa,2026-01-01\nB,2,,Toronto,2026-01-02\nC,,2.5,,\n"


def test_median_mode_zero_and_constant() -> None:
    data = Loaded(NUMBERS, {"id": "identifier"})
    median, effects = data.run(fill("qty", "median"))
    assert median["qty"].tolist()[2] == 2  # 1.5 rounds half to even
    assert effects[0].fill.invented_values == 1 and effects[0].fill.fill_value == 2
    mode, _ = data.run(fill("store", "mode"))
    assert mode["store"].tolist()[2] == "Ottawa"  # a tie: first in sort order
    zero, _ = data.run(fill("price", "zero"))
    assert zero["price"].tolist()[1] == 0.0
    constant, effects = data.run(fill("store", "constant", value="  Online\u200b  "))
    assert constant["store"].tolist()[2] == "Online"
    assert effects[0].fill.invented_values == 1
    number, _ = data.run(fill("qty", "constant", value="5"))
    assert number["qty"].tolist()[2] == 5


def test_half_to_even_median_on_whole_numbers() -> None:
    assert missing.invented_value(pd.Series([1, 2, 3, 4, None]), "median", "integer", None) == 2
    assert missing.invented_value(pd.Series([1, 2, 4, 5]), "median", "integer", None) == 3
    assert missing.invented_value(pd.Series([1.0, 2.0]), "median", "decimal", None) == 1.5


@pytest.mark.parametrize(
    "step",
    [
        fill("day", "constant", value="2026-01-01"),  # a date is never invented
        fill("day", "mode"),
        fill("id", "mode"),  # nor an identifier
        fill("id", "constant", value="Z"),
        fill("qty", "lookup", key_column="store"),  # lookup: text only
        fill("day", "lookup", key_column="store"),
        fill("id", "lookup", key_column="store"),
        fill("store", "median"),  # median and zero: numbers only
        fill("store", "zero"),
        fill("qty", "constant", value="two"),  # a constant of the column's type
        fill("qty", "constant", value="2.5"),
        fill("nope", "mode"),
        fill("store", "lookup", key_column="nope"),
    ],
)
def test_fills_that_could_invent_a_date_or_an_identifier_or_do_not_fit_are_422(
    step: FillMissing,
) -> None:
    data = Loaded(NUMBERS, {"id": "identifier"})
    with pytest.raises(InvalidParametersError) as error:
        data.run(step)
    assert "Ottawa" not in error.value.message


@pytest.mark.parametrize(
    "extra",
    [
        {"method": "constant"},  # no value
        {"method": "constant", "value": " \u200b "},  # blank once cleaned
        {"method": "constant", "value": "x" * 201},
        {"method": "mode", "value": "x"},
        {"method": "lookup"},  # no key
        {"method": "lookup", "key_column": "store"},  # itself
        {"method": "mode", "key_column": "id"},
        {"method": "guess"},
    ],
)
def test_malformed_fills_are_refused(extra: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        FillMissing.model_validate({"operation": "fill_missing", "column": "store", **extra})


def test_a_constant_text_is_cleaned_and_at_most_200_characters() -> None:
    step = fill("store", "constant", value="  " + "x" * 200 + "\u200b ")
    assert step.value == "x" * 200


def test_a_formula_constant_is_protected_in_the_csv_export() -> None:
    data = Loaded("store,amount\nOttawa,1\n,2\nToronto,3\n")
    result, _ = data.run(fill("store", "constant", value="=HYPERLINK(1)"))
    ctx = dataset(result.reset_index(drop=True), data.columns)
    answer = call(
        "group_by_dimension",
        ctx,
        metric={"column": "amount", "agg": "sum"},
        dimension="store",
    )
    table = shown_table(present(answer, "en-CA", "CAD"), raw=True)
    assert table is not None
    text = to_csv(table).decode("utf-8")
    assert '"\'=HYPERLINK(1)"' in text
    assert '"=HYPERLINK(1)"' not in text


# ----- parse_dates -----


def test_ambiguous_dates_must_be_chosen_never_guessed() -> None:
    text = "day,amount\n03/04/2026,1\n05/06/2026,2\nsoon,3\n07/08/2026,4\n09/10/2026,5\n"
    data = Loaded(text)
    assert data.profile.columns[0].inferred_type in ("string", "category")
    suggested = of(data.suggestions(), "parse_dates", "day")
    assert suggested is not None
    assert suggested.selected is False
    assert suggested.step == parse("day")
    assert suggested.dates is not None
    assert (suggested.dates.order_proven, suggested.dates.ambiguous_values) == (None, 4)
    first = suggested.dates.readings[0]
    assert (first.value, first.day_first, first.month_first) == (
        "03/04/2026",
        "2026-04-03",
        "2026-03-04",
    )
    with pytest.raises(InvalidParametersError, match="choose the day/month order"):
        data.run(parse("day"))
    day_first, effects = data.run(parse("day", "day_first"))
    assert listed(day_first["day"]) == [
        "2026-04-03",
        "2026-06-05",
        None,
        "2026-08-07",
        "2026-10-09",
    ]
    assert effects[0].failed_values == 1
    month_first, _ = data.run(parse("day", "month_first"))
    assert month_first["day"].tolist()[0] == "2026-03-04"


def test_a_proven_order_is_detected_and_ticked() -> None:
    text = "day,amount\n25/03/2026,1\n03/04/2026,2\nlater,3\n" + "01/05/2026,4\n" * 3
    data = Loaded(text)
    suggested = of(data.suggestions(), "parse_dates", "day")
    assert suggested is not None
    assert suggested.selected is True
    assert suggested.step == parse("day", "day_first")
    assert suggested.failed_values == 1
    result, _ = data.run(suggested.step)
    assert listed(result["day"])[:3] == ["2026-03-25", "2026-04-03", None]


def test_both_orders_seen_must_be_chosen() -> None:
    text = "day,amount\n25/03/2026,1\n03/25/2026,2\nnever,3\n" + "2026-05-01,4\n" * 12
    data = Loaded(text)
    suggested = of(data.suggestions(), "parse_dates", "day")
    assert suggested is not None and suggested.selected is False
    assert suggested.dates is not None
    assert (suggested.dates.failed_day_first, suggested.dates.failed_month_first) == (2, 2)
    with pytest.raises(InvalidParametersError):
        data.run(parse("day"))


def test_parsed_dates_become_a_date_column_and_iso_text_is_unchanged() -> None:
    text = 'day,amount\n2026-01-02,1\n"Jan 03, 2026",2\nnope,3\n' + "2026-01-04,4\n" * 3
    data = Loaded(text)
    result, effects = data.run(parse("day"))
    assert effects[0].rows_changed == 2  # "Jan 03, 2026" and the empty one
    assert effects[0].failed_values == 1
    profiled = profile_result(result, data.profile)
    assert profiled.profile.columns[0].inferred_type == "date"


def test_parse_dates_works_on_text_columns_only() -> None:
    data = Loaded(NUMBERS)
    with pytest.raises(InvalidParametersError, match="text columns only"):
        data.run(parse("day"))


# ----- drop_rows_with_missing -----


def test_a_drop_is_measured_after_the_fills_of_the_same_request() -> None:
    data = Loaded(PRODUCTS, {"product_id": "identifier", "amount": "revenue"})
    alone, effects = data.run(drop("category"))
    assert (len(alone), effects[0].rows_removed, effects[0].drop.sales_removed) == (3, 3, 14.0)
    both, effects = data.run(fill("category", "lookup", key_column="product_id"), drop("category"))
    assert [e.operation for e in effects] == ["fill_missing", "drop_rows_with_missing"]
    assert (len(both), effects[1].rows_removed, effects[1].drop.sales_removed) == (4, 2, 11.0)
    assert effects[1].drop.sales_total == 21.0
    assert all(x.after is None for x in effects[1].examples)


def test_a_drop_that_would_leave_no_rows_is_422() -> None:
    data = Loaded("a,b\n1,\n2,\n")
    with pytest.raises(InvalidParametersError, match="leave no rows"):
        data.run(drop("b"))


def test_sales_removed_is_empty_without_a_numeric_revenue_column() -> None:
    data = Loaded("a,b\n1,\n2,x\n")
    _, effects = data.run(drop("b"))
    assert effects[0].drop.sales_removed is None


# ----- requests -----


def test_fill_and_parse_steps_are_one_per_column() -> None:
    base = {"base_version_id": "00000000-0000-0000-0000-000000000001"}
    two_columns = [
        {"operation": "fill_missing", "column": "a", "method": "mode"},
        {"operation": "fill_missing", "column": "b", "method": "mode"},
        {"operation": "parse_dates", "column": "a"},
        {"operation": "parse_dates", "column": "b"},
    ]
    PrepareRequest.model_validate({**base, "steps": two_columns})
    for repeated in (two_columns[0], two_columns[2]):
        with pytest.raises(ValidationError):
            PrepareRequest.model_validate({**base, "steps": [repeated, repeated]})


def test_suggestions_on_a_merged_file_measure_the_lookup_after_the_merges() -> None:
    text = (
        "product_id,category,n\n"
        + "P1,Toys,1\nP1,toys ,2\nP1,Toys,3\nP1,,4\n"
        + "".join(f"P{i},Food,{i}\nP{i},Food,{i + 100}\n" for i in range(2, 30))
    )
    data = Loaded(text, {"product_id": "identifier"})
    suggested = data.suggestions()
    assert isinstance(suggested[0].step, MergeCategoryVariants)
    lookup = of(suggested, "fill_missing", "category")
    assert lookup is not None and lookup.selected
    assert lookup.fill is not None and lookup.fill.filled_values == 1


# ----- invariants -----

cells = st.one_of(st.none(), st.sampled_from(["a", "b", "c"]))
keys = st.one_of(st.none(), st.sampled_from(["k1", "k2", "k3"]))
amounts = st.one_of(st.none(), st.integers(min_value=-50, max_value=50))
frames = st.lists(st.tuples(keys, cells, amounts), min_size=1, max_size=30).map(
    lambda rows: pd.DataFrame(
        {
            "key": pd.Series([r[0] for r in rows], dtype=object),
            "value": pd.Series([r[1] for r in rows], dtype=object),
            "amount": pd.Series([r[2] for r in rows], dtype="Int64"),
        }
    )
)


@settings(deadline=None)
@given(frames, st.sampled_from(["lookup", "mode", "constant"]))
def test_a_fill_never_changes_a_present_value_or_the_row_count(
    frame: pd.DataFrame, method: str
) -> None:
    extra = {"key_column": "key"} if method == "lookup" else {}
    if method == "constant":
        extra = {"value": "z"}
    copy = frame.copy(deep=True)
    result, effects = missing.fill_missing(frame, fill("value", method, **extra), "string")
    pd.testing.assert_frame_equal(frame, copy)
    assert len(result) == len(frame)
    present = frame["value"].notna()
    assert result.loc[present, "value"].equals(frame.loc[present, "value"])
    filled = int((result["value"].notna() & ~present).sum())
    counts = effects.fill
    assert counts is not None and counts.filled_values == filled
    if method == "lookup":
        assert counts.invented_values == 0
        left = counts.several_values + counts.single_row + counts.no_value
        assert filled + left == int((~present).sum())


@settings(deadline=None)
@given(frames)
def test_a_drop_keeps_and_removes_every_row_once(frame: pd.DataFrame) -> None:
    result, effect = missing.drop_rows_with_missing(frame, drop("value"), "amount")
    assert len(result) + effect.rows_removed == len(frame)
    assert result["value"].notna().all()
    counts = effect.drop
    assert counts is not None
    kept = int(result["amount"].sum())
    assert counts.sales_removed is not None and counts.sales_total is not None
    assert kept + counts.sales_removed == counts.sales_total


# ----- code review (2026-12-22) -----


def test_dates_with_equal_day_and_month_still_parse() -> None:
    data = Loaded("d,n\n01/01/2026,1\n02/02/2026,2\n2026-03-05,3\n")
    assert data.profile.columns[0].inferred_type == "date"
    assert all(w.code != "ambiguous_date_order" for w in data.profile.warnings)
    text = Loaded("d,n\n01/01/2026,1\n02/02/2026,2\nlater,3\n" + "2026-03-05,4\n" * 12)
    result, effects = text.run(parse("d"))  # no order needed: both read the same
    assert listed(result["d"])[:3] == ["2026-01-01", "2026-02-02", None]
    assert effects[0].failed_values == 1


def test_a_zero_or_median_fill_after_a_conversion_keeps_whole_numbers() -> None:
    data = Loaded("units,n\n$1,1\n$2,2\n,3\n$4,4\n", {"units": "quantity"})
    convert = {"operation": "convert_to_numeric", "columns": ["units"]}
    for method, value in (("zero", 0), ("median", 2), ("mode", 1)):
        steps = [
            PrepareRequest.model_validate(
                {"base_version_id": "00000000-0000-0000-0000-000000000001", "steps": [convert]}
            ).steps[0],
            fill("units", method),
        ]
        result, _ = data.run(*steps)
        profiled = profile_result(result, data.profile)
        column = next(c for c in profiled.profile.columns if c.name == "units")
        assert column.inferred_type == "integer", method
        assert profiled.frame["units"].tolist()[2] == value, method


def test_a_mode_tie_goes_to_the_smaller_number() -> None:
    values = pd.Series([10, 9, 10, 9, None], dtype="Int64")
    assert missing.invented_value(values, "mode", "integer", None) == 9
    text = pd.Series(["10", "9", "10", "9", None], dtype=object)
    assert missing.invented_value(text, "mode", "integer", None) == 9


def test_a_slash_date_with_a_time_asks_for_no_order() -> None:
    """No accepted format reads "03/04/2026 10:00", so it fails either way: it is counted as
    a value that becomes empty, and no order is asked for."""
    rows = "".join(f"0{m}/0{m + 1}/2026 10:00,{m}\n" for m in range(1, 3))
    data = Loaded("d,n\n" + rows + "2026-01-01 09:00,1\n" * 30)
    suggested = of(data.suggestions(), "parse_dates", "d")
    assert suggested is not None and suggested.dates is not None
    assert suggested.selected is True
    assert suggested.dates.ambiguous_values == 0
    assert suggested.failed_values == 2


def test_lookups_are_tried_from_at_most_three_key_columns() -> None:
    keys = [f"k{i}" for i in range(8)]
    header = ",".join([*keys, "category", "n"])
    rows = [",".join([f"K{j % 4}"] * 8 + ["Toys" if j % 5 else "", str(j)]) for j in range(40)]
    data = Loaded(header + "\n" + "\n".join(rows) + "\n", dict.fromkeys(keys, "identifier"))
    suggested = of(data.suggestions(), "fill_missing", "category")
    assert suggested is not None
    tried = [
        s.step.key_column
        for s in [suggested, *suggested.fill_options]
        if isinstance(s.step, FillMissing) and s.step.method == "lookup"
    ]
    assert tried == ["k0", "k1", "k2"]


@pytest.mark.parametrize("date_columns", [10, 45])
def test_date_suggestions_are_kept_while_they_fit(date_columns: int) -> None:
    names = [f"d{i}" for i in range(date_columns)]
    rows = [",".join(names)]
    rows += [",".join(["2026-01-02"] * date_columns)] * 12
    rows += [",".join(["soon"] * date_columns)]
    data = Loaded("\n".join(rows) + "\n")
    suggested = data.suggestions()
    parses = [s for s in suggested if s.step.operation == "parse_dates"]
    assert len(suggested) <= MAX_STEPS
    assert len(parses) == min(date_columns, MAX_STEPS - 3)
