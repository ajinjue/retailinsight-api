"""What the user reads about rows without a date and the blank group (fix/undated-rows).

The texts are written by the app: the caveat comes first in AI and templated answers, the panel
note sits under "Rows used", and an answer claiming the whole file while rows were left out is
rejected. English and French.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.ai.explain import explain_result
from app.ai.whole_data import whole_data_problems
from app.presentation.format import present, raw_display
from app.presentation.templates import blank_filter_text, templated_answer
from app.schemas.analysis import PresentedResult
from tests.ai.fakes import FakeApi, json_response, message, text, thinking
from tests.analytics.helpers import call, from_csv
from tests.analytics.test_undated_rows import SALES, messy_v2

# Ten dated rows and one without a date (Ottawa, no category).
ONE_UNDATED = (
    "day,store,category,sales\n"
    + "".join(f"2026-11-{d:02d},Toronto,Toys,{d}\n" for d in range(1, 11))
    + ",Ottawa,,7\n"
)


def presented(locale: str = "en-CA", **arguments: Any) -> PresentedResult:
    return present(call("aggregate_metric", messy_v2(), metric=SALES, **arguments), locale, "CAD")


def one_undated(locale: str, **arguments: Any) -> PresentedResult:
    ctx = from_csv(ONE_UNDATED)
    result = call("aggregate_metric", ctx, metric={"column": "sales", "agg": "sum"}, **arguments)
    return present(result, locale, "CAD")


# ----- the exact texts -----


def test_included_texts_in_english() -> None:
    result = presented()
    assert result.display.undated_note == "Includes 60 rows without a date."
    answer = templated_answer(result)
    assert answer.caveats[0] == "Includes 60 rows that have no date."
    assert "Based on 19,883 rows, 60 of them without a date." in answer.details


def test_included_texts_in_french() -> None:
    result = presented("fr-CA")
    assert result.display.undated_note == "Comprend 60 lignes sans date."
    answer = templated_answer(result)
    assert answer.caveats[0] == "Comprend 60 lignes sans date."
    assert "Calculé sur 19 883 lignes, dont 60 sans date." in answer.details


def test_excluded_texts_in_english_and_french() -> None:
    last_month = {"date_range": {"preset": "last_month"}}
    en, fr = presented(**last_month), presented("fr-CA", **last_month)
    assert en.display.undated_note == "60 rows without a date are left out."
    assert fr.display.undated_note == "60 lignes sans date sont exclues."
    assert templated_answer(en).caveats[0] == "60 rows have no date and are not included."
    assert templated_answer(fr).caveats[0] == (
        "60 lignes n'ont pas de date et ne sont pas incluses."
    )
    rows = en.display.values.get("rows_used") or f"{en.row_count_used:,}"
    assert (
        f"Based on {rows} rows (60 rows without a date left out)." in templated_answer(en).details
    )


def test_one_row_reads_in_the_singular() -> None:
    period = {"date_range": {"preset": "last_7_days"}}
    en, fr = one_undated("en-CA", **period), one_undated("fr-CA", **period)
    assert en.display.undated_note == "1 row without a date is left out."
    assert fr.display.undated_note == "1 ligne sans date est exclue."
    assert templated_answer(en).caveats[0] == "1 row has no date and is not included."
    assert templated_answer(fr).caveats[0] == "1 ligne n'a pas de date et n'est pas incluse."
    included_en, included_fr = one_undated("en-CA"), one_undated("fr-CA")
    assert included_en.display.undated_note == "Includes 1 row without a date."
    assert templated_answer(included_en).caveats[0] == "Includes 1 row that has no date."
    assert templated_answer(included_fr).caveats[0] == "Comprend 1 ligne sans date."


def test_data_with_every_date_has_no_note_and_no_caveat() -> None:
    ctx = from_csv("day,sales\n2026-11-01,1\n2026-11-02,2\n")
    result = present(
        call("aggregate_metric", ctx, metric={"column": "sales", "agg": "sum"}), "en-CA", "CAD"
    )
    assert result.display.undated_note is None
    assert templated_answer(result).caveats == []


# ----- the blank group -----


@pytest.mark.parametrize(
    ("locale", "label"), [("en-CA", "(no category)"), ("fr-CA", "(non renseigné)")]
)
def test_the_blank_group_has_a_label_in_the_table_and_the_csv(locale: str, label: str) -> None:
    tool = call("group_by_dimension", messy_v2(), metric=SALES, dimension="category")
    result = present(tool, locale, "CAD")
    assert result.display.blank_label == label
    table = result.display.table
    assert table is not None
    key = table.columns.index("key")
    blank = [n for n, row in enumerate(tool.data["rows"]) if row["key"] is None]
    assert [table.rows[n][key] for n in blank] == [label]
    assert raw_display(result).table is not None
    raw = raw_display(result).table
    assert raw is not None and [raw.rows[n][key] for n in blank] == [label]
    assert result.chart_spec.type == "bar"  # the chart is kept; the website labels the bar


def test_a_column_name_is_written_as_words_in_the_english_label() -> None:
    ctx = from_csv("day,store_location,sales\n2026-11-01,,1\n2026-11-02,Ottawa,2\n")
    tool = call(
        "group_by_dimension",
        ctx,
        metric={"column": "sales", "agg": "sum"},
        dimension="store_location",
    )
    assert present(tool, "en-CA", "CAD").display.blank_label == "(no store location)"
    assert present(tool, "fr-CA", "CAD").display.blank_label == "(non renseigné)"


def test_no_label_when_every_group_has_a_value() -> None:
    ctx = from_csv("day,store,sales\n2026-11-01,A,1\n2026-11-02,B,2\n")
    tool = call(
        "group_by_dimension", ctx, metric={"column": "sales", "agg": "sum"}, dimension="store"
    )
    assert present(tool, "en-CA", "CAD").display.blank_label is None


def test_the_reply_to_a_filter_on_the_label() -> None:
    assert blank_filter_text("category", "en-CA") == (
        "Rows without a category can't be selected in a question yet.",
        'Ask for totals by category: the "(no category)" row shows them.',
    )
    assert blank_filter_text("store_location", "fr-CA") == (
        "Les lignes sans store location ne peuvent pas encore être sélectionnées dans une "
        "question.",
        "Demandez les totaux par store location : la ligne « (non renseigné) » les montre.",
    )


# ----- AI answers: the app's caveat first; whole-data claims rejected -----


def reply(body: dict[str, Any]) -> Any:
    return json_response(message([thinking(), text(json.dumps(body))]))


def draft(result: PresentedResult, headline: str, caveats: list[str]) -> dict[str, Any]:
    return {"headline": headline, "details": ["It adds up the sales amounts."], "caveats": caveats}


def test_the_app_caveat_comes_first_and_a_repeat_is_dropped() -> None:
    result = presented()
    value = result.display.values["value"]
    body = draft(
        result,
        f"Total sales come to {value}.",
        ["60 rows have no date in this file.", "Totals use the stored values.", "One more."],
    )
    explained = explain_result(FakeApi([reply(body)]).client(), "Total sales?", result)
    assert explained.answer.explanation_source == "ai"
    assert explained.answer.caveats == [
        "Includes 60 rows that have no date.",
        "Totals use the stored values.",
        "One more.",
    ]


@pytest.mark.parametrize(
    "headline",
    [
        "Total sales across the whole file come to {value}.",
        "Across all rows in the file, sales come to {value}.",
        "Sur l'ensemble du fichier, les ventes atteignent {value}.",
        "Sur toutes les lignes du fichier, les ventes atteignent {value}.",
    ],
)
def test_a_whole_file_claim_is_rejected_when_rows_were_left_out(headline: str) -> None:
    result = presented(date_range={"start": "2025-01-01", "end": "2026-11-30"})
    value = result.display.values["value"]
    bad = draft(result, headline.format(value=value), [])
    good = draft(result, f"Sales come to {value}.", [])
    api = FakeApi([reply(bad), reply(good)])
    explained = explain_result(api.client(), "Total sales?", result)
    assert explained.failures == ["whole_data"]
    assert explained.answer.headline == f"Sales come to {value}."
    assert explained.answer.caveats[0] == "60 rows have no date and are not included."
    retry = api.requests[1]["messages"][0]["content"]
    assert "must not say it covers the whole file or dataset" in retry


@pytest.mark.parametrize(
    "sentence",
    [
        "Not all rows are included.",
        "Toutes les lignes ne sont pas incluses.",
        "Pas toutes les lignes sont incluses.",
        "Not all rows in the file are included.",
        "Pas tout le fichier n'est inclus.",
        "Sales for the whole period rose.",
        "The full table is in the CSV.",
        "Sales across the full year rose.",
        # True for a period: not checked (code review), so never a false rejection.
        "Across all 1,204 transactions last month, sales rose.",
        "Every transaction last month had a store.",
        "Sur toutes les lignes du mois dernier, les ventes montent.",
    ],
)
def test_negated_or_unrelated_phrases_are_accepted(sentence: str) -> None:
    result = presented(date_range={"preset": "last_month"})
    assert whole_data_problems([sentence], result) == ()


@pytest.mark.parametrize(
    "sentence",
    [
        "The entire dataset shows growth.",
        "Every row in the file counts here.",
        "All the data in this dataset was used.",
        "Le fichier entier est utilisé.",
        "Tout le jeu de données est utilisé.",
    ],
)
def test_near_misses_of_the_negation_still_fail(sentence: str) -> None:
    result = presented(date_range={"preset": "last_month"})
    assert whole_data_problems([sentence], result) != ()


def test_whole_file_wording_is_fine_when_every_row_is_included() -> None:
    assert whole_data_problems(["Across the whole file sales rose."], presented()) == ()


@pytest.mark.parametrize(
    ("caveat", "dropped"),
    [
        ("60 rows have no date in this file.", True),
        ("60 lignes sans date ne sont pas comptées.", True),
        ("Only 1,600 rows have a promotion date.", False),
        ("Prices were updated for 60 products.", False),
        ("1 060 rows are missing a date.", False),
        # Live (2026-12-21): the date column's name between "no" and "date".
        ("60 rows have no transaction date, but they are included in the total.", True),
        ("60 rows with no transaction date were included in the totals.", True),
        ("60 rows without a transaction_date are counted.", True),
        ("60 rows are missing the transaction date.", True),
        ("60 lignes sans transaction_date sont comptées.", True),
        ("60 lignes n'ont pas de transaction date.", True),
        ("60 lignes n'ont pas d'transaction_date.", True),
        # Near misses: another column with the same count, a longer number, no negation.
        ("60 rows have no category, but they are included in the total.", False),
        ("60 rows have no ship date.", False),
        ("60 rows with no store location were included in the totals.", False),
        ("1,060 rows have no transaction date.", False),
        ("60 rows have a transaction date in 2025.", False),
        ("60 lignes sans catégorie sont comptées.", False),
    ],
)
def test_only_a_caveat_about_the_same_undated_rows_is_dropped(caveat: str, dropped: bool) -> None:
    from app.presentation.answer import StructuredAnswer
    from app.presentation.templates import with_app_caveats

    answer = StructuredAnswer(
        headline="Sales.", details=["A detail."], caveats=[caveat], explanation_source="ai"
    )
    caveats = with_app_caveats(answer, presented()).caveats
    assert (caveat not in caveats) is dropped
    assert caveats[0] == "Includes 60 rows that have no date."
