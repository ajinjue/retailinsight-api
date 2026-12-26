"""add_value_bands (PRD 10.8; owner decisions 2026-12-23): Low is up to and including the first
limit, Medium above it up to and including the second, High above the second. Known answers come
from plain pandas, outside the app."""

from __future__ import annotations

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.analytics.params import Filter
from app.preparation.enrich import bands, registry
from app.preparation.runner import validate_steps
from app.presentation.format import band_label
from app.schemas.preparation import AddValueBands, FillMissing
from tests.analytics.helpers import DEMO_CSV
from tests.enrich_helpers import Version, applied, demo_v1, settings_for, uploaded

BANDS = AddValueBands(operation="add_value_bands", column="sales_amount")


def test_equal_bands_on_the_demo_known_answer() -> None:
    sales = pd.read_csv(DEMO_CSV)["sales_amount"]
    a, b = sales.quantile([1 / 3, 2 / 3], interpolation="lower")
    assert (a, b) == (51.49, 120.49)
    counts = (
        int((sales <= a).sum()),
        int(((sales > a) & (sales <= b)).sum()),
        int((sales > b).sum()),
    )
    assert counts == (6_681, 6_575, 6_627)

    v2 = applied(demo_v1(), [BANDS])
    assert v2.frame["sales_amount_band"].value_counts().to_dict() == {
        "Low": 6_681,
        "Medium": 6_575,
        "High": 6_627,
    }
    assert v2.prepared is not None
    found = v2.prepared.effects[0].bands
    assert found is not None and found.method == "equal" and found.limits == [51.49, 120.49]
    assert [(r.label, r.rows) for r in found.bands] == [
        ("Low (up to $51.49)", 6_681),
        ("Medium (above $51.49 up to $120.49)", 6_575),
        ("High (above $120.49)", 6_627),
    ]
    column = next(c for c in v2.columns if c.column_name == "sales_amount_band")
    assert (column.inferred_type, column.confirmed_role) == ("category", "attribute")


def test_the_limits_belong_to_the_lower_band() -> None:
    values = pd.Series([1.0, 2.0, 2.0001, 5.0, 5.0001, None])
    found = bands.bands(values, bands.Limits(2.0, 5.0))
    assert found[:5].tolist() == ["Low", "Low", "Medium", "Medium", "High"]
    assert pd.isna(found[5])


def test_labels_in_english_and_french() -> None:
    limits = [51.49, 120.49]
    assert [band_label(b, limits, "en-CA", "CAD") for b in bands.BANDS] == [
        "Low (up to $51.49)",
        "Medium (above $51.49 up to $120.49)",
        "High (above $120.49)",
    ]
    assert [band_label(b, limits, "fr-CA", "CAD") for b in bands.BANDS] == [
        "Faible (jusqu'à 51,49 $)",
        "Moyen (plus de 51,49 $ jusqu'à 120,49 $)",
        "Élevé (plus de 120,49 $)",
    ]
    assert band_label("Low", [2, 5], "en-CA") == "Low (up to 2)"  # not money: plain numbers


def test_own_limits_are_kept_and_empty_bands_counted() -> None:
    step = BANDS.model_copy(update={"limits": [100.0, 10_000.0]})
    v2 = applied(demo_v1(), [step])
    assert v2.prepared is not None
    found = v2.prepared.effects[0].bands
    assert found is not None and found.method == "own" and found.bands[2].rows == 0
    sales = pd.read_csv(DEMO_CSV)["sales_amount"]
    assert found.bands[0].rows == int((sales <= 100).sum())


def test_limits_must_increase() -> None:
    with pytest.raises(ValueError, match="increasing order"):
        AddValueBands(operation="add_value_bands", column="x", limits=[5.0, 5.0])


def test_too_few_values_for_equal_groups_is_blocked() -> None:
    data = b"transaction_date,quantity,sales_amount\n" + b"".join(
        b"2026-01-0%d,1,%d.00\n" % (1 + i % 9, 10 + i) for i in range(30)
    )
    v1 = uploaded(data)
    step = AddValueBands(operation="add_value_bands", column="quantity")
    with pytest.raises(registry.EnrichRefusedError, match="too few different values"):
        validate_steps([step], v1.columns, v1.frame, settings_for())
    own = step.model_copy(update={"limits": [0.0, 1.0]})
    validate_steps([own], v1.columns, v1.frame, settings_for())


def test_a_text_column_cannot_be_banded() -> None:
    v1 = demo_v1()
    step = AddValueBands(operation="add_value_bands", column="category")
    with pytest.raises(registry.EnrichRefusedError, match="number column"):
        validate_steps([step], v1.columns, v1.frame, settings_for())


def test_equal_limits_are_recomputed_after_a_clean_and_said_so() -> None:
    data = b"transaction_date,quantity,sales_amount\n" + b"".join(
        b"2026-01-0%d,1,%s\n" % (1 + i % 9, b"" if i < 3 else b"%d.00" % i) for i in range(30)
    )
    v2 = applied(uploaded(data), [BANDS])
    fill = FillMissing(operation="fill_missing", column="sales_amount", method="zero")
    v3 = applied(v2, [fill])
    assert v3.prepared is not None and v3.prepared.refreshed is not None
    notes = v3.prepared.refreshed.notes
    assert len(notes) == 1 and notes[0].startswith("Equal-group limits of sales_amount_band")
    assert v3.frame["sales_amount_band"].notna().all()


@settings(max_examples=40, deadline=None)
@given(st.lists(st.one_of(st.none(), st.floats(-1e6, 1e6)), min_size=1, max_size=40))
def test_every_value_is_in_exactly_one_band(values: list[float | None]) -> None:
    series = pd.Series(values, dtype=float)
    limits = bands.equal_limits(series) or bands.Limits(-1.0, 1.0)
    found = bands.bands(series, limits)
    assert found.notna().tolist() == series.notna().tolist()
    assert sum(bands.band_counts(found).values()) == int(series.notna().sum())


def test_existing_columns_and_rows_never_change() -> None:
    v1: Version = demo_v1()
    v2 = applied(v1, [BANDS])
    pd.testing.assert_frame_equal(v2.frame[list(v1.frame.columns)], v1.frame)


# ----- long names (TD-094): at most 200 characters, unique, names of normal length unchanged


def _band_names(source: str, existing: list[str]) -> tuple[str, bool]:
    name, renamed, _ = registry.column_names(
        [bands.OUTPUT], source, existing, {}, registry.OPERATIONS["add_value_bands"].name
    )[bands.OUTPUT]
    return name, renamed


def test_names_of_normal_length_are_unchanged() -> None:
    a100 = "a" * 100
    assert _band_names("sales_amount", []) == ("sales_amount_band", False)
    assert _band_names("sales_amount", ["sales_amount_band"]) == (
        "sales_amount_band_from_sales_amount",
        True,
    )
    assert _band_names(a100, []) == (a100 + "_band", False)


def test_a_long_collision_name_is_cut_to_200_characters() -> None:
    a100 = "a" * 99 + "z"
    first = a100 + "_band_from_" + a100[:89]
    assert len(a100 + "_band_from_") == 111 and len(first) == 200
    assert _band_names(a100, [a100 + "_band"]) == (first, True)
    second = a100 + "_band_from_" + a100[:87] + "_2"
    assert len(second) == 200
    assert _band_names(a100, [a100 + "_band", first]) == (second, True)


def test_a_long_preferred_name_keeps_its_band_suffix() -> None:
    source = "b" * 196
    assert _band_names(source, []) == ("b" * 195 + "_band", False)


def test_long_names_that_are_identical_after_the_cut_stay_different() -> None:
    one, two = "c" * 195 + "1", "c" * 195 + "2"
    first, renamed = _band_names(one, [])
    assert (first, renamed) == ("c" * 195 + "_band", False)
    second, renamed = _band_names(two, [one, two, first])
    assert second == "c" * 195 + "_ba_2" and renamed
    assert second != first and len(second) == 200


def test_a_band_of_a_long_column_whose_name_is_taken_is_stored_and_usable() -> None:
    a95 = "m" * 94 + "z"
    header = f"transaction_date,{a95},{a95}_band\n".encode()
    rows = b"".join(b"2026-01-0%d,%d.00,x\n" % (1 + i % 9, 10 + i) for i in range(30))
    step = AddValueBands(operation="add_value_bands", column=a95, limits=[15.0, 30.0])
    v2 = applied(uploaded(header + rows), [step])
    expected = a95 + "_band_from_" + a95[:94]  # 201 characters before TD-094
    assert len(expected) == 200
    assert v2.prepared is not None
    [added] = v2.prepared.effects[0].added_columns
    assert (added.name, added.renamed) == (expected, True)
    assert expected in v2.frame.columns and (v2.frame[f"{a95}_band"] == "x").all()
    assert expected in {c.column_name for c in v2.columns}
    Filter(column=expected, op="eq", value="Low")  # can be asked about and filtered on
    # A later Clean re-derives it under the stored name.
    fill = FillMissing(operation="fill_missing", column=a95, method="zero")
    v3 = applied(v2, [fill])
    assert expected in v3.frame.columns
    assert [c for c in v3.frame.columns if c.startswith(a95 + "_band_from_")] == [expected]


def test_a_long_name_stored_before_the_cap_is_kept_and_not_called_renamed() -> None:
    source = "d" * 196
    stored = source + "_band"  # 201 characters, made before TD-094
    found = registry.column_names(
        [bands.OUTPUT],
        source,
        [source, stored],
        {bands.OUTPUT: stored},
        registry.OPERATIONS["add_value_bands"].name,
    )
    assert found == {bands.OUTPUT: (stored, False, True)}


def test_the_cut_never_splits_a_letter_from_its_accent() -> None:
    source = "a" * 194 + "é" + "z"  # the cut would fall between e and U+0301
    assert _band_names(source, []) == ("a" * 194 + "_band", False)
