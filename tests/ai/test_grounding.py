"""The grounding check: false passes (invented numbers) and false failures (legitimate text)."""

from __future__ import annotations

from functools import cache
from typing import Any

import pytest

from app.ai.grounding import check_grounding
from app.presentation.format import present
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo, from_csv

NBSP = "\u00a0"
SALES = {"column": "sales_amount", "agg": "sum"}


@cache
def _compare(locale: str) -> PresentedResult:
    result = call(
        "compare_periods",
        demo(),
        metric=SALES,
        period_a={"start": "2026-10-01", "end": "2026-10-31"},  # October: a fixed month
        period_b={"start": "2025-10-01", "end": "2025-10-31"},
    )
    return present(result, locale, "CAD")  # type: ignore[arg-type]


@cache
def _top(n: int = 5) -> PresentedResult:
    result = call("top_bottom_n", demo(), metric=SALES, dimension="store_location", n=n)
    return present(result, "en-CA", "CAD")


@cache
def _stores() -> PresentedResult:
    result = call("group_by_dimension", demo(), metric=SALES, dimension="store_location")
    return present(result, "en-CA", "CAD")


@cache
def _products() -> PresentedResult:
    csv = (
        "day,product,sales\n"
        "2026-01-05,USB-C Cable 2m,12.50\n"
        "2026-01-06,500,7.25\n"
        "2026-01-07,Mug,3\n"
    )
    ctx = from_csv(csv, roles={"sales": "revenue", "day": "date", "product": "product"})
    result = call(
        "group_by_dimension", ctx, metric={"column": "sales", "agg": "sum"}, dimension="product"
    )
    return present(result, "en-CA", "CAD")


@cache
def _filtered() -> PresentedResult:
    result = call(
        "aggregate_metric",
        demo(),
        metric=SALES,
        filters=[{"column": "quantity", "op": "gte", "value": 2}],
        date_range={"preset": "last_30_days"},
    )
    return present(result, "en-US", "CAD")


def problems(texts: list[str], result: PresentedResult) -> list[tuple[str, str]]:
    return [(p.kind, p.text) for p in check_grounding(texts, result).problems]


def v(result: PresentedResult, key: str) -> str:
    return result.display.values[key]


# ----- legitimate text passes -----


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA", "en-US", "en-GB"])
def test_every_display_string_passes_verbatim(locale: str) -> None:
    result = _compare(locale)
    texts = [f"Valeur {text}." for text in result.display.values.values()]
    assert problems(texts, result) == []


def test_french_numbers_pass_with_no_break_or_ordinary_spaces() -> None:
    result = _compare("fr-CA")
    value = v(result, "period_a.value")  # "185 445,03 $" with no-break spaces
    assert NBSP in value
    assert problems([f"Ventes de {value} en octobre 2026."], result) == []
    assert problems([f"Ventes de {value.replace(NBSP, ' ')}."], result) == []


def test_a_signed_change_passes_with_its_sign_and_the_periods_in_words() -> None:
    result = _compare("en-CA")
    pct, change = v(result, "pct_change"), v(result, "change")
    assert pct.startswith("+")
    text = f"Sales rose {pct} ({change}) between the two periods, October 2026 and October 2025."
    assert problems([text], result) == []


@pytest.mark.parametrize(
    "text",
    [
        "Sales from Oct 1 to 31, 2026 are compared with Oct 1–31, 2025.",
        "October 2026 against October 2025, in Q4 2026.",
        "Results for 2026 and 2025.",
        "Ventes du 1er au 31 octobre 2026.",
        "Data up to 2026-11-30, measured from Nov 30, 2026.",
    ],
)
def test_dates_written_another_way_pass_when_the_result_names_them(text: str) -> None:
    assert problems([text], _compare("en-CA")) == []


@pytest.mark.parametrize(
    "text",
    [
        "The top five stores by sales.",
        "Ranked #1 and 3rd of the four stores.",
        "Mississauga is 1st; the store in 2nd place follows.",
        "Le 1er magasin et le 2e.",
    ],
)
def test_structure_words_and_ranks_pass(text: str) -> None:
    result = _top(5)
    groups = int(v(result, "groups"))
    assert groups == 4  # four stores in the demo
    assert problems([text], result) == []


def test_number_words_describing_the_structure_pass() -> None:
    """The owner's examples: the two periods, both stores, top ten when n is 10."""
    assert problems(["Both periods, the two periods compared."], _compare("en-CA")) == []
    assert problems(["Both stores lead; the four stores in total."], _stores()) == []
    ten = present(
        call("top_bottom_n", demo(), metric=SALES, dimension="product_name", n=10), "en-CA", "CAD"
    )
    assert problems(["The top ten products by sales; les dix premiers."], ten) == []


def test_product_names_with_digits_pass() -> None:
    result = _products()
    cable = next(r[0] for r in result.display.table.rows if "Cable" in r[0])  # type: ignore[union-attr]
    value = result.display.table.rows[0][1]  # type: ignore[union-attr]
    assert problems([f"{cable} leads with {value}."], result) == []


def test_filter_values_and_preset_lengths_pass() -> None:
    result = _filtered()
    text = f"Orders of 2 or more units in the last 30 days brought {v(result, 'value')}."
    assert problems([text], result) == []


# ----- invented or altered numbers fail -----


@pytest.mark.parametrize(
    ("make", "kind"),
    [
        (lambda value: value.split(".")[0], "number"),  # rounded: "$185,445"
        (lambda value: "$185.4K", "glued"),
        (lambda value: "1.2M in sales", "glued"),
        (lambda value: "about 185 thousand dollars", "quantity_word"),
        (lambda value: "50%", "number"),
        (lambda value: "3x more", "glued"),
        (lambda value: "sales doubled", "quantity_word"),
    ],
)
def test_rounded_abbreviated_or_invented_numbers_fail(make: Any, kind: str) -> None:
    result = _compare("en-CA")
    found = problems([f"Sales were {make(v(result, 'period_a.value'))}."], result)
    assert found and found[0][0] == kind


def test_a_change_without_its_sign_fails() -> None:
    result = _compare("en-CA")
    unsigned = v(result, "pct_change").lstrip("+")
    assert problems([f"Sales rose {unsigned}."], result) == [("number", unsigned)]


def test_a_number_of_the_wrong_type_fails() -> None:
    result = _compare("en-CA")
    pct = v(result, "pct_change").lstrip("+").rstrip("%")  # "25.0" without the percent sign
    assert problems([f"Up +{pct} points."], result)
    rows = v(result, "period_b.rows")  # a count
    assert problems([f"Revenue of ${rows}."], result)  # shown as a currency amount


def test_another_locales_format_fails() -> None:
    fr = _compare("fr-CA")
    en_style = _compare("en-CA").display.values["period_a.value"].lstrip("$")  # "185,445.03"
    assert problems([f"Ventes de {en_style} $."], fr)
    assert problems(["Sales of 1.234,50."], _compare("en-CA"))


@pytest.mark.parametrize(
    "text",
    [
        "Sales peaked on Oct 15, 2026.",
        "Sales in September 2026.",
        "Strong Q2 2026.",
        "Compared with 2019.",
        "Data from 2026-10-15.",
    ],
)
def test_dates_the_result_does_not_name_fail(text: str) -> None:
    assert problems([text], _compare("en-CA"))


def test_number_words_that_do_not_describe_the_structure_fail() -> None:
    assert problems(["Three of the stores grew."], _stores()) == [("number_word", "Three")]
    assert problems(["The top twelve stores."], _top(5)) == [("number_word", "twelve")]


def test_a_rank_beyond_the_rows_fails() -> None:
    assert problems(["Toronto ranks #9."], _top(5)) == [("rank", "#9")]


def test_a_name_made_only_of_digits_gives_no_free_pass() -> None:
    result = _products()
    assert problems(["Product 500 sold 500 units."], result) == []  # the label itself is fine
    assert problems(["It earned $500."], result) == [("number", "$500")]


@pytest.mark.parametrize("digits", ["١٢", "１２", "m² of 5²"])
def test_non_ascii_digits_fail(digits: str) -> None:
    assert problems([f"Sales of {digits}."], _stores())


def test_numbers_in_every_text_field_are_checked() -> None:
    result = _compare("en-CA")
    ok = v(result, "period_a.value")
    found = problems(
        [f"Sales {ok}.", "Detail: 42 new customers.", "Caveat: 7 days missing."], result
    )
    assert [kind for kind, _ in found] == ["number", "number"]


CASES: list[tuple[str, dict[str, Any]]] = [
    ("aggregate_metric", {"metric": SALES, "date_range": {"preset": "year_to_date"}}),
    ("group_by_dimension", {"metric": SALES, "dimension": "category", "share": True}),
    ("top_bottom_n", {"metric": SALES, "dimension": "product_name", "n": 7}),
    ("time_series_summary", {"metric": SALES, "grain": "month"}),
    ("compare_periods", {"metric": SALES, "period_a": {"preset": "last_month"},
                         "period_b": {"preset": "last_quarter"}, "dimension": "store_location"}),
    ("correlation_check", {"x": "unit_price", "y": "quantity"}),
    ("outlier_check", {"metric": SALES, "grain": "week"}),
    ("missingness_report", {}),
    ("duplicate_report", {"subset": ["product_id", "transaction_date"]}),
    ("dataset_overview", {}),
]  # fmt: skip


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA", "en-US", "en-GB"])
@pytest.mark.parametrize(("tool", "arguments"), CASES, ids=[c[0] for c in CASES])
def test_no_display_string_of_any_tool_is_a_false_failure(
    tool: str, arguments: dict[str, Any], locale: str
) -> None:
    result = present(call(tool, demo(), **arguments), locale, "CAD")  # type: ignore[arg-type]
    texts = [f"Value {s}." for s in result.display.values.values()]
    if result.display.table is not None:
        texts += [" ; ".join(row) for row in result.display.table.rows[:50]]
    if result.display.date_range:
        texts.append(f"Period: {result.display.date_range}.")
    assert problems(texts, result) == []


@pytest.mark.parametrize(
    "text",
    [
        "Les deux périodes; tous les deux magasins.",
        "Lignes en double et ventes en double.",
        "A double-digit list of double entries.",
    ],
)
def test_ordinary_words_that_look_like_quantities_pass(text: str) -> None:
    assert problems([text], _stores()) == []


# ----- security review 2026-12-11 (M1, M2, L2) -----


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("Sales rose by twenty-five percent.", "twenty-five"),
        ("Forty two stores sold more.", "Forty two"),
        ("Les ventes de vingt-cinq magasins.", "vingt-cinq"),
        ("Hausse de soixante-et-onze ventes.", "soixante-et-onze"),
        ("Dix-sept produits.", "Dix-sept"),
        ("Zero stores fell behind.", "Zero"),
    ],
)
def test_compound_and_hyphenated_number_words_are_checked_as_one_number(
    text: str, word: str
) -> None:
    assert problems([text], _stores()) == [("number_word", word)]


def test_a_compound_word_for_a_structural_number_passes() -> None:
    twenty = present(
        call("top_bottom_n", demo(), metric=SALES, dimension="product_name", n=25), "en-CA", "CAD"
    )
    assert problems(["The top twenty-five products."], twenty) == []


@cache
def _crafted() -> PresentedResult:
    """Category names an attacker controls: a currency amount, a percentage, a dated label."""
    csv = (
        "day,category,sales\n"
        '2026-01-05,"$1,250,000.00",10\n'
        "2026-01-06,75.0%,20\n"
        "2026-01-07,2019-01-01 promo,30\n"
        "2026-01-08,1001,40\n"
    )
    ctx = from_csv(csv, roles={"sales": "revenue", "day": "date", "category": "category"})
    result = call(
        "group_by_dimension", ctx, metric={"column": "sales", "agg": "sum"}, dimension="category"
    )
    return present(result, "en-CA", "CAD")


@pytest.mark.parametrize(
    "text",
    [
        "Total revenue was $1,250,000.00.",
        "Sales grew 75.0%.",
        "Sales in January 2019.",
        "Revenue of $1,001.00.",
    ],
)
def test_category_names_never_ground_amounts_percentages_or_dates(text: str) -> None:
    assert problems([text], _crafted())


@pytest.mark.parametrize(
    "text",
    [
        "Category 1001 sold 1001 units.",  # a numeric label allows that plain number
        "The 2019-01-01 promo category.",
    ],
)
def test_category_names_may_still_be_named(text: str) -> None:
    """A label made only of a number and symbols ("$1,250,000.00") cannot be named verbatim:
    that text is indistinguishable from an invented amount (a deliberate false failure)."""
    assert problems([text], _crafted()) == []


@pytest.mark.parametrize("numeral", ["Ⅻ", "ⅰ", "〇"])
def test_letter_numerals_fail(numeral: str) -> None:
    assert problems([f"Sales up {numeral}%."], _stores())


# ----- security review round 2 (number words) -----


@cache
def _labelled_forty() -> PresentedResult:
    csv = "day,category,sales\n2026-01-05,40,10\n2026-01-06,Mugs,20\n"
    ctx = from_csv(csv, roles={"sales": "revenue", "day": "date", "category": "category"})
    result = call(
        "group_by_dimension", ctx, metric={"column": "sales", "agg": "sum"}, dimension="category"
    )
    return present(result, "en-CA", "CAD")


def test_a_label_or_count_never_grounds_a_number_word() -> None:
    assert problems(["Sales grew forty percent."], _labelled_forty()) == [("number_word", "forty")]
    assert problems(["Category 40 leads."], _labelled_forty()) == []


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("The two seventy-five percent gains.", "seventy-five"),
        ("Up twenty\u00a0five percent.", "twenty\u00a0five"),
        ("Up twenty\u2013five percent.", "twenty\u2013five"),
        ("Quatre-vingts magasins.", "Quatre-vingts"),
        ("Quatre-vingt-dix ventes.", "Quatre-vingt-dix"),
    ],
)
def test_compounds_are_found_across_separators_and_never_split(text: str, word: str) -> None:
    found = problems([text], _compare("en-CA"))
    assert [kind for kind, _ in found] == ["number_word"]
    assert found[0][1].casefold() == word.casefold()  # as written, also "quatre-vingts"


def test_zero_describes_a_displayed_zero() -> None:
    assert (
        problems(
            ["Zero columns have missing values."],
            present(call("missingness_report", demo()), "en-CA", "CAD"),
        )
        == []
    )


def test_nine_on_its_own_is_checked() -> None:
    assert problems(["Sales rose nine percent."], _stores()) == [("number_word", "nine")]
