"""add_value_bands (PRD 10.8; owner decisions 2026-12-23): Low is up to and including the first
limit, Medium above it up to and including the second, High above the second. Known answers come
from plain pandas, outside the app."""

from __future__ import annotations

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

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
