"""Cleaning operations (app/preparation): number conversion, invariants and known answers.

The known answer for the messy demo file is computed here with plain pandas from the clean
demo file and the messy file's raw text, never through the app (PRD 15.3).
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.db.repositories.datasets import NewDataset, new_dataset_columns
from app.errors import InvalidParametersError
from app.frames.loader import read_parquet_frame
from app.ingestion.csv_reader import read_csv
from app.ingestion.pipeline import to_parquet
from app.ingestion.xlsx_reader import read_xlsx
from app.preparation.numbers import Outcome, convert_value, currency_rule
from app.preparation.runner import (
    profile_result,
    run_steps,
    suggest_steps,
    validate_steps,
)
from app.profiling import ProfiledTable, profile_table
from app.schemas.datasets import DatasetColumn
from app.schemas.preparation import (
    CategoryMerge,
    ConvertToNumeric,
    MergeCategoryVariants,
    PrepStep,
    RemoveExactDuplicates,
    TrimAndNormaliseText,
)
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "sample-data"
CAD = currency_rule("CAD", "en-CA")
FR_CAD = currency_rule("CAD", "fr-CA")
USD = currency_rule("USD", "en-US")
EUR = currency_rule("EUR", "fr-CA")
NO_CURRENCY = currency_rule(None, "en-CA")


# ----- convert_to_numeric, one value -----


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1234.5", "1234.5"),
        ("12", "12"),
        ("0012", "12"),
        (".5", "0.5"),
        ("$1,234.50", "1234.5"),
        ("CA$12", "12"),
        ("12 CAD", "12"),
        ("12 cad", "12"),
        ("1,234,567", "1234567"),
        ("1,234", "1234"),  # fits both readings: the en-CA locale reads thousands
        ("12,5", "12.5"),
        ("1.234,50", "1234.5"),
        ("1 234.50 $", "1234.5"),
        ("-$12", "-12"),
        ("$-12", "-12"),
        ("12-", "-12"),
        ("(12.00)", "-12.0"),  # accounting negative
        ("($1,234.50)", "-1234.5"),
        ("-0.00", "0.0"),
    ],
)
def test_values_that_convert(value: str, expected: str) -> None:
    result = convert_value(value, CAD)
    assert (result.outcome, result.text) == (Outcome.CONVERTED, expected)


@pytest.mark.parametrize("value", ["€12.00", "US$5", "12 USD", "£3", "12 EUR"])
def test_another_currency_is_never_converted(value: str) -> None:
    result = convert_value(value, CAD)
    assert (result.outcome, result.text) == (Outcome.OTHER_CURRENCY, None)


@pytest.mark.parametrize(
    "value",
    ["(12.00", "12.00)", "--12", "(-12)", "12$34", "12kg", "abc", "12.", "12 ABC", "%5", ""],
)
def test_values_that_are_not_numbers_fail(value: str) -> None:
    result = convert_value(value, CAD)
    assert (result.outcome, result.text) == (Outcome.FAILED, None)


def test_the_business_currency_and_locale_decide() -> None:
    assert convert_value("1,234", FR_CAD).text == "1.234"  # fr-CA writes decimal commas
    assert convert_value("1 234,50 $", FR_CAD).text == "1234.5"
    assert convert_value("$5", USD).text == "5"
    assert convert_value("US$5", USD).text == "5"
    assert convert_value("CA$5", USD).outcome is Outcome.OTHER_CURRENCY
    assert convert_value("12,50 €", EUR).text == "12.5"
    assert convert_value("$12", EUR).outcome is Outcome.OTHER_CURRENCY


def test_dots_in_a_decimal_comma_locale_are_thousands() -> None:
    de = currency_rule("EUR", "de-DE")
    assert convert_value("1.234", de).text == "1234"
    assert convert_value("1.234 €", de).text == "1234"
    assert convert_value("1.234.567", de).text == "1234567"
    assert convert_value("1.5", de).text == "1.5"
    assert convert_value("12,50 €", de).text == "12.5"


def test_a_currency_written_in_letters_is_the_business_own() -> None:
    sek = currency_rule("SEK", "sv-SE")
    assert convert_value("100 kr", sek).text == "100"
    assert convert_value("100 SEK", sek).text == "100"
    assert convert_value("100 €", sek).outcome is Outcome.OTHER_CURRENCY
    assert convert_value("100 kr", CAD).outcome is Outcome.FAILED  # letters, not a currency here


def test_numbers_beyond_15_significant_digits_fail() -> None:
    assert convert_value("12345678901234567.5", CAD).outcome is Outcome.FAILED
    assert convert_value("12345678901234.5", CAD).text == "12345678901234.5"
    assert convert_value("1.50000000000000000", CAD).text == "1.5"  # trailing zeros are fine


def test_without_a_business_currency_any_currency_mark_fails() -> None:
    assert convert_value("$12", NO_CURRENCY).outcome is Outcome.FAILED
    assert convert_value("12", NO_CURRENCY).text == "12"


def test_long_whole_numbers_stay_unconverted() -> None:
    assert convert_value("1" * 15, CAD).text == "1" * 15
    assert convert_value("1" * 16, CAD).outcome is Outcome.FAILED


# ----- invariants -----

text_values = st.one_of(
    st.none(), st.sampled_from(["a", "A", " a", "a  b", "b", "Café", "cafe", "$1", "(2)", "x"])
)
frames = st.lists(st.tuples(text_values, text_values), min_size=0, max_size=30).map(
    lambda rows: pd.DataFrame(rows, columns=["p", "q"], dtype=object)
)


def _all_steps() -> list[PrepStep]:
    return [
        MergeCategoryVariants(
            operation="merge_category_variants",
            column="p",
            mapping=[CategoryMerge(from_value="A", to_value="a")],
        ),
        TrimAndNormaliseText(operation="trim_and_normalise_text", columns=["p", "q"]),
        ConvertToNumeric(operation="convert_to_numeric", columns=["q"]),
        RemoveExactDuplicates(operation="remove_exact_duplicates"),
    ]


@settings(deadline=None)
@given(frames)
def test_cleaning_never_adds_rows_or_changes_its_input(frame: pd.DataFrame) -> None:
    copy = frame.copy(deep=True)
    result, effects = run_steps(frame, _all_steps(), CAD)
    pd.testing.assert_frame_equal(frame, copy)
    assert len(result) <= len(frame)
    assert set(result.index) <= set(frame.index)
    assert len(frame) - len(result) == effects[-1].rows_removed


@settings(deadline=None)
@given(frames)
def test_duplicate_removal_and_trimming_are_idempotent(frame: pd.DataFrame) -> None:
    steps: list[PrepStep] = [
        TrimAndNormaliseText(operation="trim_and_normalise_text", columns=["p", "q"]),
        RemoveExactDuplicates(operation="remove_exact_duplicates"),
    ]
    once, _ = run_steps(frame, steps, CAD)
    twice, effects = run_steps(once, steps, CAD)
    pd.testing.assert_frame_equal(once, twice)
    assert all(e.rows_changed == 0 for e in effects)


@settings(deadline=None)
@given(frames)
def test_merges_keep_the_rows_and_change_only_mapped_spellings(frame: pd.DataFrame) -> None:
    step = MergeCategoryVariants(
        operation="merge_category_variants",
        column="p",
        mapping=[
            CategoryMerge(from_value="A", to_value="a"),
            CategoryMerge(from_value=" a", to_value="a"),
        ],
    )
    result, effects = run_steps(frame, [step], CAD)
    assert len(result) == len(frame)
    pd.testing.assert_series_equal(result["q"], frame["q"])
    changed = frame["p"].isin(["A", " a"])
    assert result.loc[changed, "p"].eq("a").all()
    assert result.loc[~changed, "p"].equals(frame.loc[~changed, "p"])
    assert effects[0].cells_changed == int(changed.sum())


def test_duplicates_count_missing_values_as_equal_and_keep_the_first() -> None:
    frame = pd.DataFrame({"a": ["x", None, "x", None], "b": [1.0, float("nan"), 1.0, float("nan")]})
    result, effects = run_steps(
        frame, [RemoveExactDuplicates(operation="remove_exact_duplicates")], CAD
    )
    assert list(result.index) == [0, 1]
    assert [(x.row_number, x.duplicate_of) for x in effects[0].examples] == [(3, 1), (4, 2)]


def test_title_upper_and_lower_case() -> None:
    frame = pd.DataFrame({"t": ["  new   york ", "OTTAWA", None]}, dtype=object)
    for case, expected in (("title", "New York"), ("upper", "NEW YORK"), ("lower", "new york")):
        step = TrimAndNormaliseText(operation="trim_and_normalise_text", columns=["t"], case=case)
        result, _ = run_steps(frame, [step], CAD)
        assert result["t"].iloc[0] == expected
        assert result["t"].iloc[2] is None


def _column(name: str, inferred: str) -> DatasetColumn:
    return DatasetColumn(
        position=0,
        column_name=name,
        source_name=name,
        inferred_type=inferred,
        suggested_role=None,
        role_confidence=None,
        needs_confirmation=True,
        confirmed_role=None,
        description=None,
        unit=None,
    )


def test_validation_messages_never_repeat_data_values() -> None:
    frame = pd.DataFrame({"c": ["Secret Value"], "n": [1]})
    columns = [_column("c", "category"), _column("n", "integer")]
    bad: list[PrepStep] = [
        MergeCategoryVariants(
            operation="merge_category_variants",
            column="c",
            mapping=[CategoryMerge(from_value="Other Secret", to_value="X")],
        ),
        ConvertToNumeric(operation="convert_to_numeric", columns=["n"]),
        TrimAndNormaliseText(operation="trim_and_normalise_text", columns=["missing"]),
    ]
    for step in bad:
        with pytest.raises(InvalidParametersError) as error:
            validate_steps([step], columns, frame)
        assert "Secret" not in error.value.message
    validate_steps([RemoveExactDuplicates(operation="remove_exact_duplicates")], columns, frame)


def test_invisible_characters_never_make_a_merge_that_cannot_be_sent() -> None:
    values = ["Toys\u200b"] * 3 + ["toys\u200b"] + ["toys"] * 5 + ["Toys"]
    frame = pd.DataFrame({"category": values}, dtype=object)
    columns = [_column("category", "category")]
    profiled = profile_table(read_csv(frame.to_csv(index=False).encode(), make_settings()))
    steps = suggest_steps(frame, profiled.profile, columns, CAD)
    merge = next(s.step for s in steps if isinstance(s.step, MergeCategoryVariants))
    result, _ = run_steps(frame, [merge], CAD)
    assert result["category"].nunique() == 1


def test_duplicates_by_an_identifier_never_remove_rows_without_one() -> None:
    frame = pd.DataFrame({"id": ["a", None, None, "a", "b"], "x": ["1", "2", "3", "4", "5"]})
    step = RemoveExactDuplicates(operation="remove_exact_duplicates", columns=["id"])
    result, effects = run_steps(frame, [step], CAD)
    assert list(result.index) == [0, 1, 2, 4]
    assert effects[0].rows_removed == 1


# ----- the messy demo file: known answer from the clean demo file -----


def _stored(profiled: ProfiledTable) -> pd.DataFrame:
    return read_parquet_frame(to_parquet(profiled))


CLEAN_OPERATIONS = frozenset(
    {
        "merge_category_variants",
        "trim_and_normalise_text",
        "convert_to_numeric",
        "remove_exact_duplicates",
    }
)


def _columns(profiled: ProfiledTable) -> list[DatasetColumn]:
    return new_dataset_columns(
        NewDataset(uuid.uuid4(), uuid.uuid4(), "n", "f", "csv", "o", "p", 1, profiled.profile)
    )


def _apply_suggested(
    profiled: ProfiledTable, operations: frozenset[str] | None = None
) -> ProfiledTable:
    """The ticked suggestions (only those of the given operations) applied, profiled again."""
    frame = _stored(profiled)
    columns = _columns(profiled)
    suggested = suggest_steps(frame, profiled.profile, columns, CAD)
    steps = [
        s.step
        for s in suggested
        if s.selected and (operations is None or s.step.operation in operations)
    ]
    cleaned, _ = run_steps(frame, steps, CAD, columns)
    return profile_result(cleaned, profiled.profile)


def _clean_everything(profiled: ProfiledTable) -> ProfiledTable:
    """Version 2 of the messy file as the Clean step made it live: the ticked cleaning steps."""
    return _apply_suggested(profiled, CLEAN_OPERATIONS)


def _expected() -> tuple[int, float, dict[str, float], float]:
    """Plain pandas on the clean demo file and the messy file's raw text."""
    clean = pd.read_csv(SAMPLE / "demo_retail_clean.csv", dtype={"transaction_id": str})
    messy = pd.read_csv(SAMPLE / "demo_retail_messy.csv", dtype=str, keep_default_na=False)
    blank_ids = set(messy.loc[messy["category"] == "", "transaction_id"])
    kept = clean[~clean["transaction_id"].isin(blank_ids)]
    by_category = kept.groupby("category")["sales_amount"].sum().round(2).to_dict()
    blank_total = round(
        float(clean.loc[clean["transaction_id"].isin(blank_ids), "sales_amount"].sum()), 2
    )
    return len(clean), round(float(clean["sales_amount"].sum()), 2), by_category, blank_total


def _assert_known_answer(result: ProfiledTable) -> None:
    rows, total, by_category, blank_total = _expected()
    frame = result.frame
    assert (rows, total) == (19_883, 2_999_853.14)
    assert len(frame) == rows
    assert result.profile.duplicate_rows == 0
    assert round(float(frame["sales_amount"].sum()), 2) == total
    got = frame.groupby("category")["sales_amount"].sum().round(2).to_dict()
    assert got == by_category
    blank = frame.loc[frame["category"].isna(), "sales_amount"].sum()
    assert round(float(blank), 2) == blank_total
    assert round(sum(got.values()) + blank_total, 2) == total
    types = {c.name: c.inferred_type for c in result.profile.columns}
    assert (types["sales_amount"], types["unit_price"]) == ("decimal", "decimal")


def test_cleaning_the_messy_csv_gives_the_clean_demo_results() -> None:
    profiled = profile_table(
        read_csv((SAMPLE / "demo_retail_messy.csv").read_bytes(), make_settings())
    )
    _assert_known_answer(_clean_everything(profiled))


@pytest.mark.slow
def test_cleaning_the_messy_xlsx_gives_the_clean_demo_results() -> None:
    data = (SAMPLE / "demo_retail_messy.xlsx").read_bytes()
    _assert_known_answer(_clean_everything(profile_table(read_xlsx(data, make_settings()))))


@pytest.mark.slow
def test_cleaning_50000_demo_shaped_rows_takes_at_most_15_seconds() -> None:
    """PRD 13: the upload target (a 50,000-row file within 15 s) holds for suggestions and for
    the preview/apply work. Frames at the 2,000,000-cell limit profile slower, uploads too
    (TD-076)."""
    messy = pd.read_csv(SAMPLE / "demo_retail_messy.csv", dtype=str, keep_default_na=False)
    rows = pd.concat([messy] * 3, ignore_index=True).head(50_000)
    profiled = profile_table(read_csv(rows.to_csv(index=False).encode(), make_settings()))
    started = time.perf_counter()
    result = _clean_everything(profiled)
    assert time.perf_counter() - started <= 15
    assert len(result.frame) == 19_883  # the repeats are exact copies
