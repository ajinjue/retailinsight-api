"""Grouping by a column Enrich derived from the date (app/analytics/calendar_groups.py)."""

from __future__ import annotations

from typing import Any

import pytest

from app.presentation.derived import derivations_of
from app.presentation.format import calendar_label, present
from app.presentation.templates import templated_answer
from tests.analytics.helpers import call, dataset
from tests.enrich_helpers import applied, both_steps, demo_enriched, settings_for, uploaded

SALES = {"agg": "sum", "column": "sales_amount"}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def by(dimension: str, tool: str = "group_by_dimension", **extra: Any) -> Any:
    version = demo_enriched()
    return call(
        tool, dataset(version.frame, version.columns), metric=SALES, dimension=dimension, **extra
    )


def shown(result: Any, locale: str = "en-CA") -> Any:
    version = demo_enriched()
    types = {c.column_name: c.inferred_type for c in version.columns}
    return present(result, locale, "CAD", types, derivations_of(version.columns))


def test_weekdays_come_in_calendar_order_with_a_rank() -> None:
    result = by("day_of_week")
    rows = result.data["rows"]
    assert [r["key"] for r in rows] == WEEKDAYS
    assert {r["key"]: r["rank"] for r in rows}["Saturday"] == 1
    assert {r["key"]: r["rank"] for r in rows}["Tuesday"] == 7
    assert result.grouping["normalise"] == "per_day"
    assert result.grouping["normalise_reason"] == "unequal_days"
    assert "share_pct" not in rows[0]  # a share of per-day averages means nothing
    ascending = by("day_of_week", sort="asc").data["rows"]
    assert [r["key"] for r in ascending] == WEEKDAYS
    assert {r["key"]: r["rank"] for r in ascending}["Tuesday"] == 1


def test_months_pooling_two_years_are_compared_per_day_and_said_so() -> None:
    result = by("month")
    assert [r["key"] for r in result.data["rows"]][:2] == ["January", "February"]
    assert result.grouping["normalise_reason"] == "pooled_years"
    assert result.grouping["pooled_keys"] == [
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
    ]
    assert result.grouping["pooled_years"] == [2025, 2026]
    june = next(r for r in result.data["rows"] if r["key"] == "June")
    assert june["days"] == 60
    answer = templated_answer(shown(result))
    assert answer.details[0] == (
        "June to November include days from more than one year (2025 and 2026), so each value is "
        "an average per day with recorded sales, not a total."
    )
    french = templated_answer(shown(result, "fr-CA"))
    assert french.details[0] == (
        "Juin à novembre comprennent des jours de plus d'une année (2025 et 2026) : chaque valeur "
        "est donc une moyenne par jour avec des ventes, pas un total."
    )


def test_one_winter_across_new_year_is_not_pooled() -> None:
    result = by("season")
    assert result.grouping["pooled_keys"] == ["summer", "autumn"]


def test_years_and_weeks_are_periods_and_keep_totals() -> None:
    for dimension in ("year", "week"):
        result = by(dimension)
        assert result.grouping["normalise"] == "none"
        assert "days" not in result.data["rows"][0]
    total = sum(r["value"] for r in by("year").data["rows"])
    assert round(total, 2) == 2999853.14


def test_a_mean_is_never_switched_to_per_day() -> None:
    result = (
        by("day_of_week", metric_agg=None)
        if False
        else call(
            "group_by_dimension",
            dataset(demo_enriched().frame, demo_enriched().columns),
            metric={"agg": "mean", "column": "sales_amount"},
            dimension="day_of_week",
        )
    )
    assert result.grouping["normalise"] == "none"


def test_top_bottom_n_ranks_per_day_too() -> None:
    result = by("day_of_week", "top_bottom_n", n=3)
    assert [(r["rank"], r["key"], round(r["value"], 2)) for r in result.data["rows"]] == [
        (1, "Saturday", 6905.30),
        (2, "Friday", 6303.12),
        (3, "Sunday", 6150.25),
    ]
    assert result.grouping["normalise"] == "per_day"


def test_undated_rows_never_form_a_group() -> None:
    text = "transaction_date,sales_amount\n2026-01-03,10\n2026-01-04,20\n2026-01-05,30\n,40\n"
    base = uploaded(text.encode())
    version = applied(base, both_steps())
    result = call(
        "group_by_dimension",
        dataset(version.frame, version.columns),
        metric=SALES,
        dimension="is_weekend",
    )
    assert {r["key"] for r in result.data["rows"]} == {True, False}
    assert [w.code for w in result.warnings] == ["undated_rows"]
    assert result.warnings[0].count == 1 and result.warnings[0].included is False


def test_holiday_counts_for_the_caveats() -> None:
    result = by("is_public_holiday")
    assert result.data["calendar_days"] == {
        "with_sales": 548,
        "without_sales": 0,
        "flagged_days": 12,
        "holidays_without_sales": 0,
    }
    assert result.grouping["holiday_place"] == {
        "country": "CA",
        "region": "ON",
        "years": [2025, 2026],
    }


def test_closed_days_and_holidays_without_sales_are_counted() -> None:
    days = ["2025-06-28", "2025-06-29", "2025-06-30", "2025-07-02", "2025-07-03"]  # no July 1
    text = "transaction_date,sales_amount\n" + "\n".join(f"{d},10" for d in days)
    version = applied(uploaded(text.encode()), both_steps())
    result = call(
        "group_by_dimension",
        dataset(version.frame, version.columns),
        metric=SALES,
        dimension="is_public_holiday",
    )
    assert result.data["calendar_days"] == {
        "with_sales": 5,
        "without_sales": 1,
        "flagged_days": 0,
        "holidays_without_sales": 1,
    }
    types = {c.column_name: c.inferred_type for c in version.columns}
    answer = templated_answer(present(result, "en-CA", "CAD", types))
    assert (
        "1 day in this period has no sales recorded (a public holiday, for example a closed day) "
        "and is not counted in the averages."
    ) in answer.caveats


@pytest.mark.parametrize(
    ("output", "value", "en", "fr"),
    [
        ("day_of_week", "Saturday", "Saturday", "samedi"),
        ("month", "June", "June", "juin"),
        ("quarter", "Q3", "Q3", "T3"),
        ("season", "autumn", "autumn", "automne"),
        ("is_weekend", True, "Weekend", "Fin de semaine"),
        ("is_weekend", False, "Weekdays", "Jours de semaine"),
        ("is_public_holiday", True, "Public holidays", "Jours fériés"),
        ("is_public_holiday", False, "Other days", "Autres jours"),
        ("is_holiday_week", False, "Other weeks", "Autres semaines"),
        ("holiday_name", None, "(no holiday)", "(aucun jour férié)"),
    ],
)
def test_labels_in_english_and_french(output: str, value: Any, en: str, fr: str) -> None:
    assert calendar_label(output, value, "en-CA") == en
    assert calendar_label(output, value, "fr-CA") == fr


def test_holiday_names_in_french_from_the_package() -> None:
    place = {"country": "CA", "region": "ON", "years": [2025, 2026]}
    assert calendar_label("holiday_name", "Canada Day", "fr-CA", place) == "Fête du Canada"
    assert calendar_label("holiday_name", "Canada Day", "en-CA", place) == "Canada Day"


def test_stored_values_are_the_same_for_every_locale() -> None:
    english, french = shown(by("day_of_week")), shown(by("day_of_week"), "fr-CA")
    assert english.data == french.data
    assert [r[1] for r in french.display.table.rows] == [
        "lundi",
        "mardi",
        "mercredi",
        "jeudi",
        "vendredi",
        "samedi",
        "dimanche",
    ]


def test_templated_headline_names_the_first_ranked_group_per_day() -> None:
    answer = templated_answer(shown(by("day_of_week")))
    assert answer.headline == (
        "Total sales_amount per day by day_of_week: Saturday comes first with $6,905.30 a day."
    )
    assert answer.details[0] == (
        "Each value is an average per day with recorded sales: the group's total divided by its "
        "days with sales (Saturday: 78 days)."
    )
    french = templated_answer(shown(by("day_of_week"), "fr-CA"))
    assert french.headline.startswith("Total de sales_amount par jour, par day_of_week : samedi")


def test_holiday_answers_say_how_few_days_and_never_a_cause() -> None:
    answer = templated_answer(shown(by("is_public_holiday")))
    assert answer.caveats == [
        "Only 12 of 548 days with sales were public holidays (Canada, Ontario): few days, and "
        "the difference does not show its cause."
    ]
    french = templated_answer(shown(by("is_public_holiday"), "fr-CA"))
    assert french.caveats == [
        "Seuls 12 des 548 jours avec des ventes étaient fériés (Canada, Ontario) : c'est peu de "
        "jours, et l'écart n'en montre pas la cause."
    ]


def test_derived_notes_for_how_this_was_calculated() -> None:
    assert shown(by("season")).display.derived_notes == [
        "season: the meteorological season of transaction_date (northern hemisphere, winter is "
        "December to February)."
    ]
    assert shown(by("month"), "fr-CA").display.derived_notes == [
        "month : le mois de transaction_date, de janvier à décembre, toutes années confondues."
    ]
    assert shown(by("store_location")).display.derived_notes == []


def test_missingness_and_overview_leave_derived_columns_out_of_missing_counts() -> None:
    version = demo_enriched()
    ctx = dataset(version.frame, version.columns)
    missing = call("missingness_report", ctx)
    names = [c["column"] for c in missing.data["columns"]]
    assert "holiday_name" not in names and missing.data["derived_left_out"] == 10
    asked = call("missingness_report", ctx, columns=["holiday_name"])
    assert asked.data["columns"][0]["missing"] > 19_000 and "derived_left_out" not in asked.data
    overview = call("dataset_overview", ctx)
    assert (overview.data["column_count"], overview.data["derived_column_count"]) == (23, 10)
    v1 = call("dataset_overview", dataset(*_v1()))
    assert overview.data["missing_cells"] == v1.data["missing_cells"]
    types = {c.column_name: c.inferred_type for c in version.columns}
    assert templated_answer(present(overview, "en-CA", "CAD", types)).headline == (
        "The dataset has 19,883 rows and 23 columns (10 of them added by Enrich)."
    )


def _v1() -> tuple[Any, Any]:
    from tests.enrich_helpers import demo_v1

    return demo_v1().frame, demo_v1().columns


def test_a_place_without_a_region_still_labels() -> None:
    version = applied(
        uploaded(b"transaction_date,sales_amount\n2025-07-01,5\n2025-07-02,7\n"),
        both_steps(),
        settings_for("Canada", None),
    )
    result = call(
        "group_by_dimension",
        dataset(version.frame, version.columns),
        metric=SALES,
        dimension="is_public_holiday",
    )
    types = {c.column_name: c.inferred_type for c in version.columns}
    answer = templated_answer(present(result, "en-CA", "CAD", types))
    assert "public holiday (Canada)" in answer.caveats[0]


def test_every_app_sentence_fits_the_answer_limits() -> None:
    """With the longest place name and large counts, in both languages."""
    from app.presentation.answer import CAVEAT_WORDS, DETAIL_WORDS, count_words
    from app.presentation.calendar_notes import _TEXT

    fields = {
        "example": "Jours de semaine",
        "days": "1,234",
        "keys": "June to November",
        "years": "2024, 2025 and 2026",
        "flagged": "1,234",
        "total": "12,345",
        "place": "Canada, Newfoundland and Labrador",
        "n": "1,234",
        "m": "123",
        "country": "Canada",
        "first": "x",
        "last": "y",
        "built": "Canada, Newfoundland and Labrador",
        "now": "Canada, Prince Edward Island",
        # A money column whose input changed role (the longest names a column can have).
        "column": "unit_price_calc_from_sales_amount_including_taxes",
        "source": "sales_amount_including_taxes_and_shipping",
        "role": "de quantités",
    }
    for language in ("en", "fr"):
        if language == "fr":  # the region as the French text names it
            fields |= {"place": "Canada, Terre-Neuve-et-Labrador", "flagged": "1 234"}
        for key, template in _TEXT[language].items():
            text = template.format(**fields)
            if key.startswith("stale."):  # a refusal, not an answer item: the reply's own cap
                assert len(text) <= 300, (language, key)
                continue
            limit = DETAIL_WORDS if key.split(".")[0] in ("per_day", "pooled") else CAVEAT_WORDS
            assert count_words(text) <= limit, (language, key)


def test_pooled_months_across_new_year_are_named_as_runs() -> None:
    from app.presentation.calendar_notes import _keys

    keys = ["January", "February", "March", "October", "November", "December"]
    assert _keys("month", keys, "en-CA") == "October to March"
    assert _keys("month", ["June", "July", "August", "October"], "en-CA") == (
        "June to August and October"
    )
    assert _keys("month", ["June", "August"], "fr-CA") == "juin et août"


def test_a_share_question_keeps_totals_and_shares() -> None:
    result = by("is_weekend", share=True)
    assert result.grouping["normalise"] == "none"
    assert {r["key"] for r in result.data["rows"]} == {True, False}
    assert round(sum(r["share_pct"] for r in result.data["rows"]), 6) == 100
    assert result.chart_spec.type == "donut"
    per_day = by("store_location", normalise="per_day", share=True)
    assert per_day.chart_spec.type != "donut" and "share_pct" not in per_day.data["rows"][0]


def test_days_and_holidays_without_sales_make_one_caveat() -> None:
    days = ["2025-06-28", "2025-06-29", "2025-06-30", "2025-07-03", "2025-07-04"]
    text = "transaction_date,sales_amount\n" + "\n".join(f"{d},10" for d in days)
    version = applied(uploaded(text.encode()), both_steps())
    result = call(
        "group_by_dimension",
        dataset(version.frame, version.columns),
        metric=SALES,
        dimension="is_public_holiday",
    )
    types = {c.column_name: c.inferred_type for c in version.columns}
    caveats = templated_answer(present(result, "en-CA", "CAD", types)).caveats
    assert caveats[-1] == (
        "2 days in this period have no sales recorded (1 a public holiday, perhaps closed) and "
        "are not counted in the averages."
    )


def test_an_ai_repeat_of_the_few_holidays_caveat_is_dropped() -> None:
    """The live E02 answer (2026-12-23) repeated the app's caveat in its own words."""
    from app.presentation.answer import StructuredAnswer
    from app.presentation.templates import with_app_caveats

    result = shown(by("is_public_holiday"))
    draft = StructuredAnswer(
        headline="Per day, public holidays averaged $5,211.53 in sales.",
        details=["Sales were averaged per day."],
        caveats=[
            "Only 12 public holiday days are included, so the comparison rests on a small sample.",
            "Holidays fall on 12 different weeks.",  # holiday and 12: a repeat too
            "Store hours on 120 days are unknown.",  # another count: kept
        ],
        explanation_source="ai",
    )
    caveats = with_app_caveats(draft, result).caveats
    assert caveats == [
        "Only 12 of 548 days with sales were public holidays (Canada, Ontario): few days, and "
        "the difference does not show its cause.",
        "Store hours on 120 days are unknown.",
    ]
    french = shown(by("is_public_holiday"), "fr-CA")
    draft_fr = draft.model_copy(update={"caveats": ["Seuls 12 jours fériés sont inclus."]})
    assert len(with_app_caveats(draft_fr, french).caveats) == 1
