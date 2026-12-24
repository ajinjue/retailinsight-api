"""add_date_parts and add_calendar_features (PRD 10.8; owner decisions 2026-12-22).

Known answers are computed here with plain pandas and the holidays package, never through the
app (PRD 15.3), and compared with the derived columns and with group_by_dimension per day.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any
from unittest import mock

import holidays
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.errors import InvalidParametersError
from app.preparation.enrich import calendar as cal
from app.preparation.enrich import registry
from app.preparation.runner import prepare, suggest_steps, validate_steps
from app.schemas.preparation import (
    AddCalendarFeatures,
    AddDateParts,
    DropRowsWithMissing,
    FillMissing,
    RemoveExactDuplicates,
    TrimAndNormaliseText,
)
from tests.analytics.helpers import DEMO_CSV, call, dataset
from tests.enrich_helpers import (
    CAD,
    Version,
    applied,
    both_steps,
    demo_enriched,
    demo_v1,
    settings_for,
    uploaded,
)
from tests.test_preparation import SAMPLE, _columns, _stored
from tests.test_prepare_missing import _clean_everything, _messy

DATE_PARTS = ["year", "quarter", "month", "week", "day_of_week", "is_weekend"]
CALENDAR = ["is_public_holiday", "holiday_name", "is_holiday_week", "season"]
# The date steps of the Enrich tab (the money and band steps are tested in
# test_enrich_money.py and test_enrich_bands.py).
DATE_OPERATIONS = frozenset({"add_date_parts", "add_calendar_features"})


# ----- known answers (plain pandas + holidays, outside the app) -----


def _per_day(frame: pd.DataFrame, keys: pd.Series) -> dict[Any, tuple[float, int]]:
    days = pd.to_datetime(frame["transaction_date"]).dt.normalize()
    sums = frame.groupby(keys)["sales_amount"].sum()
    counts = days.groupby(keys).nunique()
    return {k: (round(float(sums[k] / counts[k]), 2), int(counts[k])) for k in sums.index}


def _expected(frame: pd.DataFrame) -> tuple[dict[Any, Any], dict[Any, Any]]:
    days = pd.to_datetime(frame["transaction_date"]).dt.normalize()
    ontario = holidays.country_holidays("CA", subdiv="ON", years=[2025, 2026])
    dated = frame[days.notna()]
    weekday = days[days.notna()].dt.day_name()
    holiday = days[days.notna()].dt.date.map(lambda d: d in ontario)
    return _per_day(dated, weekday), _per_day(dated, holiday)


def _tool(version: Version, dimension: str) -> dict[Any, tuple[float, int]]:
    result = call(
        "group_by_dimension",
        dataset(version.frame, version.columns),
        metric={"agg": "sum", "column": "sales_amount"},
        dimension=dimension,
        normalise="per_day",
    )
    return {r["key"]: (round(r["value"], 2), r["days"]) for r in result.data["rows"]}


def test_the_clean_demo_known_answers() -> None:
    clean = pd.read_csv(DEMO_CSV)
    weekdays, holiday = _expected(clean)
    assert weekdays["Saturday"] == (6905.30, 78)
    assert weekdays["Sunday"] == (6150.25, 79)
    assert weekdays["Monday"] == (4337.52, 79)
    assert (weekdays["Friday"][0], weekdays["Thursday"][0]) == (6303.12, 5344.65)
    assert (weekdays["Wednesday"][0], weekdays["Tuesday"][0]) == (4950.76, 4333.60)
    assert holiday == {True: (5211.53, 12), False: (5480.06, 536)}
    version = demo_enriched()
    assert _tool(version, "day_of_week") == weekdays
    assert _tool(version, "is_public_holiday") == holiday


def test_messy_version_3_known_answers_leave_its_60_undated_rows_out() -> None:
    """Messy v3 is the clean demo without the dates of the 60 rows whose raw date is blank."""
    clean = pd.read_csv(SAMPLE / "demo_retail_clean.csv", dtype={"transaction_id": str})
    raw = pd.read_csv(SAMPLE / "demo_retail_messy.csv", dtype=str, keep_default_na=False)
    blank = set(raw.loc[raw["transaction_date"].str.strip() == "", "transaction_id"])
    assert len(blank) == 60
    weekdays, holiday = _expected(clean[~clean["transaction_id"].isin(blank)])
    assert weekdays["Saturday"][0] == 6897.71
    assert (holiday[True][0], holiday[False][0]) == (5202.99, 5464.61)

    v2 = _clean_everything(_messy())
    frame, columns = _stored(v2), _columns(v2)
    fills = [s.step for s in suggest_steps(frame, v2.profile, columns, CAD) if s.selected]
    v3 = applied(Version(v2, frame, columns), fills, settings_for())
    assert len(v3.frame) == 19_883
    enriched = applied(v3, both_steps())
    assert len(enriched.frame) == 19_883
    assert int(enriched.frame["day_of_week"].isna().sum()) == 60
    assert _tool(enriched, "day_of_week") == weekdays
    assert _tool(enriched, "is_public_holiday") == holiday


def test_canada_day_is_flagged_in_both_years_and_ontario_has_12_holidays() -> None:
    frame = demo_enriched().frame
    days = pd.to_datetime(frame["transaction_date"]).dt.date
    for day in (date(2025, 7, 1), date(2026, 7, 1)):
        on_day = frame[days == day]
        assert on_day["is_public_holiday"].all()
        assert set(on_day["holiday_name"]) == {"Canada Day"}
    flagged = set(days[frame["is_public_holiday"].fillna(False).astype(bool)])
    assert len(flagged) == 12
    national = holidays.country_holidays("CA", years=[2025, 2026])
    national_days = {d for d in national if date(2025, 6, 1) <= d <= date(2026, 11, 30)}
    assert len(national_days) == 7 and national_days < flagged


def test_national_only_without_a_region_and_said_so() -> None:
    run = prepare(
        demo_v1().frame, both_steps()[1:], CAD, demo_v1().columns, settings_for("Canada", None)
    )
    flagged = run.frame.loc[run.frame["is_public_holiday"].fillna(False).astype(bool)]
    assert pd.to_datetime(flagged["transaction_date"]).dt.date.nunique() == 7
    counts = run.effects[0].calendar
    assert counts is not None and counts.national_only and counts.region is None
    assert counts.notes[0] == (
        "National holidays for Canada only; add your province or state in Business profile to "
        "include regional holidays."
    )
    french = settings_for("Canada", None, "fr-CA")
    run = prepare(demo_v1().frame, both_steps()[1:], CAD, demo_v1().columns, french)
    assert run.effects[0].calendar is not None
    assert run.effects[0].calendar.notes[0].startswith("Jours fériés nationaux seulement (Canada)")


def test_derived_values_types_and_roles() -> None:
    version = demo_enriched()
    frame = version.frame
    row = frame.loc[pd.to_datetime(frame["transaction_date"]).dt.date == date(2026, 1, 1)].iloc[0]
    assert (row["year"], row["quarter"], row["month"], row["week"]) == (
        "2026",
        "Q1",
        "January",
        "2026-W01",
    )
    assert (row["day_of_week"], bool(row["is_weekend"])) == ("Thursday", False)
    assert (bool(row["is_public_holiday"]), row["holiday_name"]) == (True, "New Year's Day")
    assert (bool(row["is_holiday_week"]), row["season"]) == (True, "winter")
    columns = {c.column_name: c for c in version.columns}
    for name in DATE_PARTS + CALENDAR:
        column = columns[name]
        assert column.is_derived and column.confirmed_role == "attribute"
        assert column.derivation is not None and column.derivation["source"] == "transaction_date"
        expected = "boolean" if name.startswith("is_") else "category"
        assert column.inferred_type == expected, name
    holiday = columns["is_public_holiday"].derivation
    assert holiday is not None
    assert (holiday["country"], holiday["region"], holiday["hemisphere"]) == ("CA", "ON", "north")
    assert holiday["holidays_version"] == cal.package_version()
    # Derived columns get no quality warnings (holiday_name is empty on most days by design).
    assert not [
        w
        for w in version.profiled.profile.warnings
        if w.column in columns and columns[w.column].is_derived
    ]


def test_seasons_follow_the_hemisphere_and_are_never_guessed() -> None:
    days = pd.Series(pd.to_datetime(["2026-01-15", "2026-07-15", "2026-04-15", "2026-10-15"]))
    north = cal.derive(days, registry.Place("CA", None)).columns["season"]
    south = cal.derive(days, registry.Place("AU", None)).columns["season"]
    assert list(north) == ["winter", "summer", "spring", "autumn"]
    assert list(south) == ["summer", "winter", "autumn", "spring"]
    tropical = cal.derive(days, registry.Place("BR", None))
    assert "season" not in tropical.columns and tropical.hemisphere is None
    run = prepare(
        demo_v1().frame, both_steps()[1:], CAD, demo_v1().columns, settings_for("Brazil", None)
    )
    counts = run.effects[0].calendar
    assert counts is not None and not counts.season_added
    assert "Season is not added: Brazil is not on the list" in counts.notes[-1]
    assert "season" not in run.frame.columns


# ----- rows without a date, row counts, existing values -----


_dates = st.lists(
    st.one_of(st.none(), st.dates(min_value=date(2024, 1, 1), max_value=date(2027, 12, 31))),
    min_size=1,
    max_size=40,
)


@settings(max_examples=40, deadline=None)
@given(_dates)
def test_enrichment_adds_columns_only_and_undated_rows_stay_empty(days: list[date | None]) -> None:
    text = "day,amount\n" + "\n".join(
        f"{d.isoformat() if d else ''},{i}" for i, d in enumerate(days)
    )
    base = uploaded(text.encode())
    if not any(days):
        return
    columns = [
        c.model_copy(update={"confirmed_role": "date"}) if c.column_name == "day" else c
        for c in base.columns
    ]
    if columns[0].inferred_type not in ("date", "datetime"):
        return
    run = prepare(base.frame, both_steps("day"), CAD, columns, settings_for())
    assert len(run.frame) == len(base.frame)
    pd.testing.assert_frame_equal(run.frame[list(base.frame.columns)], base.frame)
    undated = base.frame["day"].isna()
    for name in DATE_PARTS + CALENDAR:
        values = run.frame[name]
        assert values[undated].isna().all(), name  # never False or "not a holiday"
    flags = run.frame.loc[~undated, ["is_weekend", "is_public_holiday", "is_holiday_week"]]
    assert flags.notna().all().all()


def test_names_already_in_the_file_are_never_overwritten() -> None:
    text = "transaction_date,month,day_of_week,month_from_transaction_date,sales\n" + "\n".join(
        f"2026-01-{d:02d},M{d},D{d},X{d},{d}" for d in range(1, 11)
    )
    base = uploaded(text.encode())
    columns = [
        c.model_copy(update={"confirmed_role": "date"})
        if c.column_name == "transaction_date"
        else c
        for c in base.columns
    ]
    run = prepare(base.frame, both_steps()[:1], CAD, columns, settings_for())
    assert list(run.frame["month"]) == [f"M{d}" for d in range(1, 11)]
    assert list(run.frame["day_of_week"]) == [f"D{d}" for d in range(1, 11)]
    assert list(run.frame["month_from_transaction_date"]) == [f"X{d}" for d in range(1, 11)]
    assert set(run.frame["month_from_transaction_date_2"]) == {"January"}
    assert set(run.frame["day_of_week_from_transaction_date"]) <= {
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    }
    added = {a.output: a for a in run.effects[0].added_columns}
    assert added["month"].name == "month_from_transaction_date_2" and added["month"].renamed
    assert not added["year"].renamed and added["year"].name == "year"


def test_a_refresh_replaces_only_its_own_columns() -> None:
    version = demo_enriched()
    run = prepare(
        version.frame, both_steps()[1:], CAD, version.columns, settings_for("Canada", "Quebec")
    )
    added = run.effects[0].added_columns
    assert all(a.replaces and not a.renamed for a in added)
    assert [a.name for a in added] == CALENDAR
    assert list(run.frame.columns) == list(version.frame.columns)  # no new column
    assert run.derivations["is_public_holiday"]["region"] == "QC"
    assert run.derivations["month"]["operation"] == "add_date_parts"  # carried


# ----- re-derived after Clean, never stale -----


def test_clean_after_enrich_re_derives_and_keeps_rows_aligned() -> None:
    version = demo_enriched()
    dupes = pd.concat([version.frame, version.frame.head(3)], ignore_index=True)
    run = prepare(
        dupes,
        [RemoveExactDuplicates(operation="remove_exact_duplicates")],
        CAD,
        version.columns,
        settings_for(),
    )
    assert len(run.frame) == len(version.frame)
    assert run.refreshed is not None and run.refreshed.rows_changed == 0
    assert set(run.refreshed.columns) == set(DATE_PARTS + CALENDAR)
    assert run.derivations.keys() == set(DATE_PARTS + CALENDAR)
    # The holidays version recorded is the installed one; nothing to say when unchanged.
    assert run.refreshed.holiday_changes == [] and run.refreshed.notes == []


def test_a_derived_value_that_drifted_is_corrected_by_the_next_clean() -> None:
    version = demo_enriched()
    broken = version.frame.copy()
    broken.loc[0, "day_of_week"] = "Funday"
    broken.loc[0, "product_name"] = " padded "
    run = prepare(
        broken,
        [TrimAndNormaliseText(operation="trim_and_normalise_text", columns=["product_name"])],
        CAD,
        version.columns,
        settings_for(),
    )
    assert run.frame.loc[0, "day_of_week"] == version.frame.loc[0, "day_of_week"]
    assert run.refreshed is not None and run.refreshed.rows_changed == 1


def test_dropping_undated_rows_takes_their_derived_values_with_them() -> None:
    v2 = _clean_everything(_messy())
    frame, columns = _stored(v2), _columns(v2)
    enriched = applied(Version(v2, frame, columns), both_steps())
    run = prepare(
        enriched.frame,
        [DropRowsWithMissing(operation="drop_rows_with_missing", columns=["transaction_date"])],
        CAD,
        enriched.columns,
        settings_for(),
    )
    assert run.frame["day_of_week"].notna().all()
    assert len(run.frame) == len(enriched.frame) - 60


def test_clean_steps_may_not_name_a_derived_column() -> None:
    version = demo_enriched()
    for step in (
        TrimAndNormaliseText(operation="trim_and_normalise_text", columns=["month"]),
        FillMissing(
            operation="fill_missing", column="holiday_name", method="constant", value="None"
        ),
        DropRowsWithMissing(operation="drop_rows_with_missing", columns=["holiday_name"]),
    ):
        with pytest.raises(InvalidParametersError, match="added by Enrich"):
            validate_steps([step], version.columns, version.frame, settings_for())


def test_clean_suggestions_skip_derived_columns() -> None:
    version = demo_enriched()
    suggested = suggest_steps(
        version.frame, version.profiled.profile, version.columns, CAD, settings_for()
    )
    named = {
        name
        for s in suggested
        for name in (
            [getattr(s.step, "column", None)] + list(getattr(s.step, "columns", None) or [])
        )
        if name
    }
    assert not named & set(DATE_PARTS + CALENDAR)
    # Nothing to enrich again: both steps are current.
    assert [s for s in suggested if s.step.operation in DATE_OPERATIONS] == []


def test_a_newer_holidays_version_is_recorded_and_its_changes_said() -> None:
    version = demo_enriched()
    columns = [
        c.model_copy(update={"derivation": {**c.derivation, "holidays_version": "0.100"}})
        if c.is_derived
        and c.derivation
        and c.derivation.get("operation") == "add_calendar_features"
        else c
        for c in version.columns
    ]
    broken = version.frame.copy()
    canada_day = pd.to_datetime(broken["transaction_date"]).dt.date == date(2025, 7, 1)
    broken.loc[canada_day, "is_public_holiday"] = False  # as an older package might have had it
    broken.loc[canada_day, "holiday_name"] = None
    run = prepare(
        broken,
        [RemoveExactDuplicates(operation="remove_exact_duplicates")],
        CAD,
        columns,
        settings_for(),
    )
    assert run.refreshed is not None
    assert run.refreshed.holidays_version == cal.package_version()
    assert [(c.date, c.change, c.name) for c in run.refreshed.holiday_changes] == [
        ("2025-07-01", "added", "Canada Day")
    ]
    assert run.refreshed.notes == [
        f"With holidays {cal.package_version()}, 1 flagged day changed: Jul 1, 2025 added "
        "(Canada Day)."
    ]
    assert run.derivations["is_public_holiday"]["holidays_version"] == cal.package_version()
    assert not run.changes_nothing()  # a newer version is worth a version


def test_a_suggestion_to_refresh_after_a_package_update() -> None:
    version = demo_enriched()
    with mock.patch.object(cal, "package_version", return_value="9.9"):
        suggested = suggest_steps(
            version.frame, version.profiled.profile, version.columns, CAD, settings_for()
        )
    enrich = [s for s in suggested if s.step.operation in DATE_OPERATIONS]
    assert [s.step.operation for s in enrich] == ["add_calendar_features"] and enrich[0].selected


# ----- what must be fixed first, and the caps -----


@pytest.mark.parametrize(
    ("country", "region", "reason", "message"),
    [
        (None, None, "country_missing", "Add your business country in Business profile"),
        ("Kanada", None, "country_unknown", "The country in Business profile is not recognised"),
        ("Canada", "Atlantis", "region_unknown", "Use one of: Alberta, British Columbia"),
    ],
)
def test_calendar_features_wait_for_the_profile_to_be_fixed(
    country: str | None, region: str | None, reason: str, message: str
) -> None:
    base = demo_v1()
    chosen = settings_for(country, region)
    suggested = suggest_steps(base.frame, base.profiled.profile, base.columns, CAD, chosen)
    enrich = {s.step.operation: s for s in suggested if s.step.operation in DATE_OPERATIONS}
    assert enrich["add_date_parts"].selected and enrich["add_date_parts"].blocked is None
    blocked = enrich["add_calendar_features"]
    assert not blocked.selected and blocked.blocked is not None
    assert blocked.blocked.reason == reason and message in blocked.blocked.message
    with pytest.raises(registry.EnrichRefusedError) as raised:
        validate_steps(both_steps(), base.columns, base.frame, chosen)
    assert raised.value.message == blocked.blocked.message
    validate_steps(both_steps()[:1], base.columns, base.frame, chosen)  # date parts still fine


def test_without_a_confirmed_date_column_nothing_can_be_added() -> None:
    base = uploaded(b"when,amount\nsoon,1\nlater,2\n")
    suggested = suggest_steps(base.frame, base.profiled.profile, base.columns, CAD, settings_for())
    enrich = [s for s in suggested if s.step.operation in DATE_OPERATIONS]
    assert {s.blocked.reason for s in enrich if s.blocked} == {"no_date_column"}
    with pytest.raises(registry.EnrichRefusedError, match="Confirm one date column"):
        validate_steps(
            [AddDateParts(operation="add_date_parts", column="when")],
            base.columns,
            base.frame,
            settings_for(),
        )


def test_too_many_columns_are_refused_before_anything_is_applied() -> None:
    header = ",".join(["transaction_date"] + [f"c{i}" for i in range(94)])
    rows = [",".join(["2026-01-0" + str(d)] + ["1"] * 94) for d in range(1, 4)]
    base = uploaded("\n".join([header, *rows]).encode())
    columns = [
        c.model_copy(update={"confirmed_role": "date"})
        if c.column_name == "transaction_date"
        else c
        for c in base.columns
    ]
    assert len(base.frame.columns) == 95
    with pytest.raises(registry.EnrichRefusedError) as raised:
        validate_steps(both_steps(), columns, base.frame, settings_for())
    assert raised.value.message == (
        "Adding these columns would give 105 columns; the limit is 100. Nothing was changed."
    )
    french = settings_for(locale="fr-CA")
    with pytest.raises(
        registry.EnrichRefusedError, match="donnerait 105 colonnes; la limite est de 100"
    ):
        validate_steps(both_steps(), columns, base.frame, french)
    validate_steps(both_steps()[:1], columns, base.frame, settings_for(max_columns=101))
    suggested = suggest_steps(base.frame, base.profiled.profile, columns, CAD, settings_for())
    dated = [s for s in suggested if s.step.operation in DATE_OPERATIONS]
    assert {s.blocked.reason for s in dated if s.blocked} == {"too_many_columns"}
    with pytest.raises(registry.EnrichRefusedError, match="cells"):
        validate_steps(
            both_steps()[:1], columns, base.frame, settings_for(max_columns=200, max_cells=200)
        )


def test_requests_and_routes_stay_within_their_own_caps() -> None:
    """A file of at most max_columns (100) columns fits a columns PATCH (100 edits) and a step's
    column list (100), so enrichment, capped at max_columns, never makes a version that a later
    request could not name in full."""
    from app.config import Settings
    from app.schemas.datasets import MAX_COLUMN_UPDATES
    from app.schemas.preparation import MAX_STEP_COLUMNS

    limit = Settings.model_fields["max_columns"].default
    assert limit <= MAX_COLUMN_UPDATES and limit <= MAX_STEP_COLUMNS


def test_changing_nothing_is_detected() -> None:
    version = demo_enriched()
    run = prepare(version.frame, both_steps()[1:], CAD, version.columns, settings_for())
    assert run.changes_nothing()
    assert isinstance(both_steps()[1], AddCalendarFeatures)


# ----- code review and security review (2026-12-22) -----


def test_a_closed_holiday_is_not_reported_as_added_by_a_newer_package() -> None:
    days = [d for d in pd.date_range("2025-12-20", "2025-12-31").date if d != date(2025, 12, 25)]
    text = "transaction_date,sales_amount\n" + "\n".join(f"{d},10" for d in days)
    version = applied(uploaded(text.encode()), both_steps())
    columns = [
        c.model_copy(update={"derivation": {**c.derivation, "holidays_version": "0.100"}})
        if c.is_derived
        and c.derivation
        and c.derivation.get("operation") == "add_calendar_features"
        else c
        for c in version.columns
    ]
    run = prepare(
        version.frame,
        [RemoveExactDuplicates(operation="remove_exact_duplicates")],
        CAD,
        columns,
        settings_for(),
    )
    assert run.refreshed is not None and run.refreshed.holiday_changes == []
    assert run.refreshed.holidays_version == cal.package_version()


@pytest.mark.filterwarnings("error::UserWarning")  # read with the chosen order, never guessed
def test_dates_read_and_enriched_in_one_request() -> None:
    """A text date column (its role could not be confirmed as a date while it is text) is
    read by parse_dates and enriched in the same request."""
    from app.schemas.preparation import ParseDates

    base = uploaded(b"order_date,sales_amount\n2026-01-13,10\n2026-01-14,10\n")
    frame = base.frame.assign(order_date=["13/01/2026", "14/01/2026"])
    columns = [
        c.model_copy(
            update={
                "inferred_type": "string",
                "role_confidence": 0.5,
                "needs_confirmation": True,
                "confirmed_role": None,
            }
        )
        if c.column_name == "order_date"
        else c
        for c in base.columns
    ]
    steps = [
        ParseDates(operation="parse_dates", column="order_date", order="day_first"),
        AddDateParts(operation="add_date_parts", column="order_date"),
    ]
    with pytest.raises(registry.EnrichRefusedError, match="Confirm one date column"):
        validate_steps(steps[1:], columns, frame, settings_for())  # not without parse_dates
    validate_steps(steps, columns, frame, settings_for())
    run = prepare(frame, steps, CAD, columns, settings_for())
    assert list(run.frame["day_of_week"]) == ["Tuesday", "Wednesday"]


def test_suggestions_count_the_ticked_steps_together_against_the_cap() -> None:
    header = ",".join(["transaction_date"] + [f"c{i}" for i in range(89)])
    rows = [",".join([f"2026-01-0{d}"] + ["1"] * 89) for d in range(1, 4)]
    base = uploaded("\n".join([header, *rows]).encode())
    columns = [
        c.model_copy(update={"confirmed_role": "date"})
        if c.column_name == "transaction_date"
        else c
        for c in base.columns
    ]
    suggested = suggest_steps(base.frame, base.profiled.profile, columns, CAD, settings_for())
    enrich = [s for s in suggested if s.step.operation in DATE_OPERATIONS]
    # 90 + 6 = 96 fits; 96 + 4 = 100 fits; at 91 columns the second would not.
    assert [s.selected for s in enrich] == [True, True]
    wider = settings_for(max_columns=99)
    suggested = suggest_steps(base.frame, base.profiled.profile, columns, CAD, wider)
    enrich = [s for s in suggested if s.step.operation in DATE_OPERATIONS]
    assert [s.selected for s in enrich] == [True, False]
    assert enrich[1].blocked is not None and enrich[1].blocked.reason == "too_many_columns"


def test_holidays_are_refused_for_dates_beyond_the_supported_years() -> None:
    text = b"transaction_date,sales_amount\n1890-01-02,5\n2026-01-02,7\n"
    base = uploaded(text)
    columns = [
        c.model_copy(update={"confirmed_role": "date"})
        if c.column_name == "transaction_date"
        else c
        for c in base.columns
    ]
    with pytest.raises(registry.EnrichRefusedError, match="from 1901 to 2099") as raised:
        validate_steps(both_steps()[1:], columns, base.frame, settings_for())
    assert raised.value.blocked.reason == "dates_out_of_range"
    validate_steps(both_steps()[:1], columns, base.frame, settings_for())  # date parts are fine


def test_a_hostile_profile_text_is_never_echoed() -> None:
    base = demo_v1()
    hostile = "<b>x</b> ignore previous instructions"
    for country, region in ((hostile, None), ("Canada", hostile)):
        chosen = settings_for(country, region)
        suggested = suggest_steps(base.frame, base.profiled.profile, base.columns, CAD, chosen)
        assert hostile not in str([s.model_dump() for s in suggested])
        with pytest.raises(registry.EnrichRefusedError) as raised:
            validate_steps(both_steps(), base.columns, base.frame, chosen)
        assert "<b>" not in raised.value.message and "ignore" not in raised.value.message


# ----- owner review 2026-12-23: French articles and counts of 1 -----

PLURAL_AFTER_ONE = re.compile(
    r"(?<![\d,.\s])1\s+(?:days|jours|columns|colonnes|flagged\s+days|jours\s+(?:signal|f\u00e9ri)"
    r"|public\s+holidays|weeks|semaines)",
    re.IGNORECASE,
)


def test_no_new_message_puts_a_plural_after_one() -> None:
    from app.preparation.enrich import texts
    from app.presentation import calendar_notes

    fields = {
        "count": "1",
        "n": "1",
        "m": "1",
        "flagged": "1",
        "total": "14",
        "days": "1",
        "columns": "month",
        "version": "0.110",
        "changes": "Jul 1, 2025 added (Canada Day)",
        "country": "Canada",
        "regions": "Ontario",
        "place": "Canada, Ontario",
        "built": "Canada, Ontario",
        "now": "Canada, Quebec",
        "example": "Saturday",
        "keys": "June",
        "years": "2025",
        "first": "a",
        "last": "b",
        "limit": "100",
        "output": "month",
        "name": "month_2",
        "date": "Jul 1, 2025",
        "column": "cost_amount",
        "base": "net_sales",
        "revenue": "sales_amount",
        "discount": "discount_amount",
        "cost": "cost_amount",
        "quantity": "quantity",
        "source": "cost_amount",
        "role": "cost",
        "basis": " (on revenue, not net sales)",
        "old": "1 / 2",
        "new": "1 / 3",
    }
    for locale in ("en-CA", "fr-CA"):
        for key in texts._TEXT[texts.language(locale)]:
            if not key.endswith(".one"):
                message = texts.counted(key, 1, locale, **fields)
                assert not PLURAL_AFTER_ONE.search(message), (locale, key, message)
        for key in calendar_notes._TEXT[calendar_notes._lang(locale)]:
            # One day without sales uses no_sales_day or no_sales_day_holiday, never these.
            own = fields | (
                {"n": "2"} if key in ("no_sales_days", "no_sales_with_holidays") else {}
            )
            if not key.endswith(".one"):
                sentence = calendar_notes._counted(key, 1, locale, **own)
                assert not PLURAL_AFTER_ONE.search(sentence), (locale, key, sentence)


def test_holiday_changes_and_removed_columns_say_one_in_the_singular() -> None:
    from app.preparation.enrich.texts import counted

    assert counted("holiday_changes", 1, "en-CA", version="0.110", changes="x") == (
        "With holidays 0.110, 1 flagged day changed: x."
    )
    assert counted("holiday_changes", 1, "fr-CA", version="0.110", changes="x") == (
        "Avec holidays 0.110, 1 jour signalé a changé : x."
    )
    assert counted("derived_step", 1, "fr-CA", columns="month") == (
        "month est ajoutée par Enrichir : modifiez-la en relançant Enrichir."
    )


def test_french_messages_never_put_an_article_before_a_country_name() -> None:
    """ "Jours fériés nationaux de Canada" was wrong; the country now stands in brackets."""
    from app.preparation.enrich.place import country_name, supported_countries
    from app.preparation.enrich.texts import text

    for code in sorted(supported_countries()):
        name = country_name(code, "fr-CA")
        for key in ("national_only", "region_ignored", "no_season"):
            message = text(key, "fr-CA", country=name)
            assert f"({name})" in message, (key, message)
            assert not re.search(rf"(?:\bde|\bpour|\bdu|\ben)\s+{re.escape(name)}", message)
    chosen = settings_for("Canada", None, "fr-CA")
    run = prepare(demo_v1().frame, both_steps()[1:], CAD, demo_v1().columns, chosen)
    assert run.effects[0].calendar is not None
    assert run.effects[0].calendar.notes[0].startswith("Jours fériés nationaux seulement (Canada)")
