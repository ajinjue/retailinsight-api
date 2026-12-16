"""TD-058: three narrow wordings the grounding check now accepts, and their near misses.

Accepted (owner decision, 2026-12-16), in English and French:
1. "close to zero" / "near zero" / "proche de zéro" / "près de zéro" for a correlation whose
   shown coefficient is below 0.10 in absolute value.
2. "the two" / "these two" / "ces deux" + columns, measures, variables (correlation_check)
   or periods (compare_periods).
3. A product code or ISO date shown exactly in the result rows (P1060, 2025-06-01), also next
   to punctuation.
Every accepted phrase has at least two similar wrong phrases that must still fail; invented
numbers, counts, dates, currencies and dataset text get no new way through.
"""

from __future__ import annotations

from functools import cache

import pytest

from app.ai.grounding import check_grounding
from app.presentation.format import present
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, demo, from_csv

SALES = {"column": "sales_amount", "agg": "sum"}
# Pearson coefficients shown as 0.10 and -0.05 (12 rows, x = 1..12).
Y_AT_0_10 = [43, 25, 28, 12, 20, 4, 18, 35, 38, 40, 24, 27]
Y_AT_MINUS_0_05 = [36, 17, 12, 49, 9, 16, 32, 39, 32, 43, 3, 20]


def _xy(ys: list[int]) -> str:
    return "day,x,y\n" + "".join(f"2024-01-{i + 1:02d},{i + 1},{y}\n" for i, y in enumerate(ys))


@cache
def corr_small(locale: str = "en-CA") -> PresentedResult:
    """S24: discount_amount against sales_amount, Spearman: 0.09."""
    result = call(
        "correlation_check", demo(), x="discount_amount", y="sales_amount", method="spearman"
    )
    return present(result, locale, "CAD")  # type: ignore[arg-type]


@cache
def corr_large(locale: str = "en-CA") -> PresentedResult:
    """S25: sales_amount against cost_amount in Electronics, Pearson: 0.99."""
    result = call(
        "correlation_check",
        demo(),
        x="sales_amount",
        y="cost_amount",
        filters=[{"column": "category", "op": "eq", "value": "Electronics"}],
    )
    return present(result, locale, "CAD")  # type: ignore[arg-type]


@cache
def corr_of(ys: tuple[int, ...]) -> PresentedResult:
    return present(call("correlation_check", from_csv(_xy(list(ys))), x="x", y="y"), "en-CA", "CAD")


@cache
def zero_total() -> PresentedResult:
    """A non-correlation result that shows 0 ($0.00)."""
    ctx = from_csv("day,store,sales\n2024-01-01,A,0\n2024-01-02,B,0\n", roles={"sales": "revenue"})
    return present(
        call("aggregate_metric", ctx, metric={"column": "sales", "agg": "sum"}), "en-CA", "CAD"
    )


@cache
def compare(locale: str = "en-CA") -> PresentedResult:
    result = call(
        "compare_periods",
        demo(),
        metric=SALES,
        period_a={"start": "2026-10-01", "end": "2026-10-31"},
        period_b={"start": "2025-10-01", "end": "2025-10-31"},
    )
    return present(result, locale, "CAD")  # type: ignore[arg-type]


@cache
def total() -> PresentedResult:
    return present(call("aggregate_metric", demo(), metric=SALES), "en-CA", "CAD")


@cache
def duplicates(locale: str = "en-CA") -> PresentedResult:
    """S30: the examples show [P1014, 2025-06-01], [P1075, 2025-06-01], [P1060, 2025-06-01]."""
    result = call("duplicate_report", demo(), subset=["product_id", "transaction_date"])
    return present(result, locale, "CAD")  # type: ignore[arg-type]


@cache
def labelled_codes() -> PresentedResult:
    """Products named by codes, including money and period look-alikes, and a code inside a
    longer label."""
    csv = (
        "day,product,sales\n"
        "2026-01-05,P1060,12.50\n"
        "2026-01-06,US500,7.25\n"
        "2026-01-07,RS500,3\n"
        "2026-01-08,FY2027,4\n"
        "2026-01-09,Q32026,5\n"
        "2026-01-10,Promo P2040 bundle,6\n"
    )
    ctx = from_csv(csv, roles={"sales": "revenue", "day": "date", "product": "product"})
    result = call(
        "group_by_dimension", ctx, metric={"column": "sales", "agg": "sum"}, dimension="product"
    )
    return present(result, "en-CA", "CAD")


def ok(text: str, result: PresentedResult) -> bool:
    return check_grounding([text], result).ok


def kinds(text: str, result: PresentedResult) -> set[str]:
    return {p.kind for p in check_grounding([text], result).problems}


# ----- 1. "close to zero" for a small correlation -----


def test_the_s24_coefficient_is_0_09_and_s25_is_0_99() -> None:
    assert corr_small().display.values["coefficient"] == "0.09"
    assert corr_small("fr-CA").display.values["coefficient"] == "0,09"
    assert corr_large().display.values["coefficient"] == "0.99"
    assert corr_of(tuple(Y_AT_0_10)).display.values["coefficient"] == "0.10"
    assert corr_of(tuple(Y_AT_MINUS_0_05)).display.values["coefficient"] == "-0.05"


@pytest.mark.parametrize(
    "text",
    [
        "The correlation is close to zero (0.09).",
        "At 0.09, the coefficient is near zero.",
        "Discounts and sales move together only weakly: the coefficient is very close to zero.",
        "The correlation remains near zero.",
    ],
)
def test_close_to_zero_passes_for_a_small_coefficient(text: str) -> None:
    assert ok(text, corr_small()), check_grounding([text], corr_small()).problems


@pytest.mark.parametrize(
    "text",
    [
        "La corrélation est proche de zéro (0,09).",
        "Le coefficient est très près de zéro.",
        "Le coefficient est proche de zero.",
    ],
)
def test_proche_de_zero_passes_in_french(text: str) -> None:
    assert ok(text, corr_small("fr-CA")), check_grounding([text], corr_small("fr-CA")).problems


def test_a_small_negative_coefficient_is_close_to_zero_too() -> None:
    assert ok("The coefficient is close to zero (-0.05).", corr_of(tuple(Y_AT_MINUS_0_05)))
    # The subject must come right before the phrase (an allow-list), so a number between
    # them is not accepted: "The coefficient, -0.05, is close to zero." uses the template.
    assert not ok("The coefficient, -0.05, is close to zero.", corr_of(tuple(Y_AT_MINUS_0_05)))


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("The correlation is close to zero.", "large"),  # 0.99
        ("The coefficient is near zero.", "large"),
        ("La corrélation est proche de zéro.", "large_fr"),
        ("The correlation is close to zero.", "at_0_10"),  # the threshold itself fails
        ("Sales were close to zero.", "zero_total"),  # not a correlation, though 0 is shown
        ("Sales were near zero.", "total"),
        ("The correlation is not close to zero.", "small"),  # negated
        ("The correlation isn't really near zero.", "small"),
        ("The correlation is far from zero.", "small"),
        ("La corrélation n'est pas proche de zéro.", "small_fr"),
        ("La corrélation est loin de zéro.", "small_fr"),
        ("Discounts were close to zero dollars.", "small"),  # a unit or amount
        ("The share is close to zero percent.", "small"),
        ("La remise est proche de zéro dollar.", "small_fr"),
        ("The coefficient is close to two.", "small"),  # another number word
        # Security review L2: only the correlation or coefficient may be "close to zero".
        ("Near zero: 0.09.", "small"),
        ("The correlation is nowhere near zero.", "small"),
        ("The correlation is anything but close to zero.", "small"),
        ("The correlation is hardly close to zero.", "small"),
        ("The correlation is far from being close to zero.", "small"),
        ("The correlation is not, by any measure, close to zero.", "small"),
        ("The p-value is close to zero.", "small"),
        ("Discounts are close to zero.", "small"),
        ("La corrélation est loin d'être proche de zéro.", "small_fr"),
        ("La corrélation n'est guère proche de zéro.", "small_fr"),
    ],
)
def test_close_to_zero_near_misses_fail(text: str, result: str) -> None:
    results = {
        "small": corr_small(),
        "small_fr": corr_small("fr-CA"),
        "large": corr_large(),
        "large_fr": corr_large("fr-CA"),
        "at_0_10": corr_of(tuple(Y_AT_0_10)),
        "zero_total": zero_total(),
        "total": total(),
    }
    assert not ok(text, results[result])


def test_close_to_zero_never_excuses_an_invented_number() -> None:
    assert not ok("The coefficient is close to zero, at 0.04.", corr_small())
    assert not ok("Close to zero: 0.09, about $5,000.00 in discounts.", corr_small())


# ----- 2. "the two columns" and "the two periods" -----


@pytest.mark.parametrize(
    ("text", "locale"),
    [
        ("The two columns move together closely (0.99).", "en-CA"),
        ("These two measures rise and fall together.", "en-CA"),
        ("The two variables are strongly linked.", "en-CA"),
        ("Ces deux colonnes évoluent ensemble (0,99).", "fr-CA"),
        ("Ces deux mesures sont fortement liées.", "fr-CA"),
    ],
)
def test_the_two_columns_passes_for_a_correlation(text: str, locale: str) -> None:
    assert ok(text, corr_large(locale)), check_grounding([text], corr_large(locale)).problems


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA"])
def test_the_two_periods_passes_for_a_comparison(locale: str) -> None:
    text = "The two periods differ." if locale == "en-CA" else "Ces deux périodes diffèrent."
    assert ok(text, compare(locale))


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("The two products sell best.", "corr"),  # not what the tool compares
        ("The two periods are linked.", "corr"),  # a correlation compares columns
        ("The two columns total 2 million.", "corr"),  # an amount attached
        ("The two hundred columns move together.", "corr"),  # a wrong count
        ("Two million in sales.", "corr"),
        ("The two columns add up to the total.", "total"),  # not a correlation
        ("Ces deux produits se vendent le mieux.", "corr_fr"),
        ("Ces deux colonnes totalisent 2 millions.", "corr_fr"),
        ("The three columns move together.", "corr"),
    ],
)
def test_the_two_near_misses_fail(text: str, result: str) -> None:
    results = {"corr": corr_large(), "corr_fr": corr_large("fr-CA"), "total": total()}
    assert not ok(text, results[result])


# ----- 3. codes and ISO dates shown in the result -----


@pytest.mark.parametrize(
    "text",
    [
        "The most repeated pair is P1060 on 2025-06-01.",
        "Repeated: P1060, P1075 and P1014.",
        "Examples (P1060) all fall on 2025-06-01.",
        "P1060: 4 rows on 2025-06-01.",
        "See P1014; P1075.",
    ],
)
def test_codes_and_iso_dates_from_the_examples_pass(text: str) -> None:
    assert ok(text, duplicates()), check_grounding([text], duplicates()).problems


def test_codes_and_iso_dates_pass_in_french() -> None:
    # 4 is the shown number of occurrences of P1060, so "4 fois" is grounded.
    assert ok("Le produit P1060 revient 4 fois le 2025-06-01.", duplicates("fr-CA"))
    assert ok("Exemples : P1060, P1075 et P1014.", duplicates("fr-CA"))
    assert not ok("Le produit P1060 revient 9 fois le 2025-06-01.", duplicates("fr-CA"))
    assert not ok("Le produit P1061 se répète le 2025-06-01.", duplicates("fr-CA"))


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("P1061 repeats most.", "glued"),  # a code the result does not show
        ("P10600 repeats most.", "glued"),  # a longer code
        ("XP1060 repeats most.", "glued"),
        ("P1060k repeats most.", "glued"),
        ("p1060 repeats most.", "glued"),  # case-sensitive
        ("P1060-B repeats most.", "glued"),
        ("Duplicates fall on 2025-06-02.", "date"),  # a date the result does not show
        ("Duplicates fall on 2025-13-01.", "date"),
        ("Duplicates fall on June 1, 2025.", "date"),  # only the exact ISO form is shown
        ("P1060 dollars were repeated.", "glued"),  # as an amount
        ("P1060 million rows.", "glued"),
        ("Up P1060 %.", "glued"),
        ("A change of -P1060.", "glued"),  # signed
        ("A change of +P1060.", "glued"),
        ("Costs were $P1060.", "glued"),
        ("Costs were $ P1060.", "glued"),
        ("P1060 units repeated.", "glued"),
    ],
)
def test_code_and_date_near_misses_fail(text: str, kind: str) -> None:
    assert kind in kinds(text, duplicates())


def test_a_code_never_excuses_an_invented_number_beside_it() -> None:
    assert not ok("P1060 repeats 9 times on 2025-06-01.", duplicates())
    assert not ok("P1060 cost $12.00.", duplicates())


def test_a_shown_code_label_passes_but_never_as_an_amount() -> None:
    result = labelled_codes()
    assert ok("P1060 sold the most.", result)
    assert not ok("P1060 dollars came in.", result)
    assert not ok("Sales were $P1060.", result)


@pytest.mark.parametrize("label", ["US500", "RS500", "FY2027", "Q32026"])
def test_money_and_period_look_alikes_are_never_masked(label: str) -> None:
    # Even when a product is named this way, the code reads as money (US500, RS500) or a
    # period (FY2027, Q32026), so it keeps failing as glued text (the template is used).
    assert "glued" in kinds(f"{label} sold well.", labelled_codes())


def test_a_code_inside_a_longer_label_gives_nothing_new() -> None:
    result = labelled_codes()
    assert ok("Promo P2040 bundle sold well.", result)  # the whole label, as before
    assert "glued" in kinds("P2040 sold well.", result)


def test_an_iso_date_inside_a_label_stays_a_label() -> None:
    csv = "day,promo,sales\n2026-01-05,2019-01-01 promo,12.50\n2026-01-06,Spring,7.25\n"
    ctx = from_csv(csv, roles={"sales": "revenue", "day": "date"})
    result = present(
        call(
            "group_by_dimension", ctx, metric={"column": "sales", "agg": "sum"}, dimension="promo"
        ),
        "en-CA",
        "CAD",
    )
    assert "date" in kinds("Sales peaked on 2019-01-01.", result)


# ----- security review of TD-058 (2026-12-16) -----

NBSP, NNBSP, ACUTE = chr(0xA0), chr(0x202F), chr(0x301)


@pytest.mark.parametrize(
    "text",
    [
        "P1060.5 units were repeated.",  # M1: digits after a masked code
        "P1060.50 USD.",
        "P1060,000 rows.",
        "On 2025-06-01.5% of rows repeat.",  # after a masked ISO date
        "Up .5% overall.",  # the older case: a decimal part on its own
        "Costs of .50 USD.",
        "1.P1060 repeats.",
    ],
)
def test_a_decimal_part_around_a_masked_value_fails(text: str) -> None:
    assert not ok(text, duplicates())


def test_a_decimal_part_after_a_code_fails_in_french() -> None:
    assert not ok("P1060,50 $ en double.", duplicates("fr-CA"))


@pytest.mark.parametrize(
    "text",
    [
        f"Costs were ${NBSP}{NBSP}P1060.",  # L1: doubled no-break spaces
        f"P1060{NBSP}{NBSP}units repeated.",
        f"P1060{NBSP}{NNBSP}$ repeated.",
        f"P1060{ACUTE} dollars repeated.",  # L1: a combining mark
        "Total:$ P1060 repeated.",  # a symbol glued to punctuation
    ],
)
def test_spacing_and_combining_tricks_around_a_code_fail(text: str) -> None:
    assert not ok(text, duplicates())


def test_spacing_tricks_after_close_to_zero_fail() -> None:
    assert not ok(f"The correlation is close to zero{NBSP}{NBSP}percent.", corr_small())
    assert not ok(f"The correlation is close to zero{NNBSP}dollars.", corr_small())


def test_a_combining_mark_after_zero_makes_another_word_with_no_number() -> None:
    # NFC turns "zero" + U+0301 into "zeró": no longer the accepted phrase and no number, so
    # nothing is masked; any number beside it is still checked.
    text = f"The correlation is close to zero{ACUTE} percent."
    assert ok(text, corr_small())
    assert not ok(f"The correlation is close to zero{ACUTE}, at 5 percent.", corr_small())
    assert not ok(f"P10{ACUTE}60 repeats.", duplicates())  # a mark after a digit never composes


def test_ordinary_text_with_single_spaces_still_passes() -> None:
    assert ok(f"P1060 repeats on{NBSP}2025-06-01.", duplicates())
    value = duplicates("fr-CA").display.values["duplicate_rows"]
    assert ok(f"Il y a {value} lignes en double.", duplicates("fr-CA"))


@cache
def prefix_examples() -> PresentedResult:
    """L3: one shown example is a prefix of a value the table does not show."""
    rows = "".join(f"2026-01-{d:02d},P1060\n2026-01-{d:02d},P1060\n" for d in (5, 6))
    rows += "2026-01-07,P10\n2026-01-07,P10\n"
    ctx = from_csv("day,product\n" + rows, roles={"day": "date"})
    return present(call("duplicate_report", ctx, subset=["product"]), "en-CA", "CAD")


def test_a_value_matching_only_part_of_a_shown_cell_gives_nothing() -> None:
    result = prefix_examples()
    cells = [cell for row in result.display.table.rows for cell in row]  # type: ignore[union-attr]
    assert "P1060" in cells and "P10" in cells  # both shown here, so both pass
    assert ok("P1060 and P10 repeat.", result)
    # P106 is a substring of a shown cell but no shown value: it fails.
    assert not ok("P106 repeats.", result)


# ----- from the saved drafts of 20261216T113134Z (owner, 2026-12-16) -----

S24_DRAFT_1 = (
    "A coefficient of 0.09 is close to zero, so larger discounts do not clearly go with larger "
    "sales amounts in this data."
)


@pytest.mark.parametrize(
    ("text", "locale"),
    [
        (S24_DRAFT_1, "en-CA"),
        ("The correlation of 0.09 is very close to zero.", "en-CA"),
        ("Un coefficient de 0,09 est proche de zéro.", "fr-CA"),
        ("Une corrélation d'un 0,09 reste près de zéro.", "fr-CA"),
    ],
)
def test_of_the_shown_coefficient_before_close_to_zero_passes(text: str, locale: str) -> None:
    assert ok(text, corr_small(locale)), check_grounding([text], corr_small(locale)).problems


def test_of_a_negative_coefficient_needs_its_sign() -> None:
    result = corr_of(tuple(Y_AT_MINUS_0_05))
    assert ok("A coefficient of -0.05 is close to zero.", result)
    assert not ok("A coefficient of 0.05 is close to zero.", result)  # sign dropped


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("A coefficient of 0.12 is close to zero.", "small"),  # not the shown 0.09
        ("A coefficient of 0.99 is close to zero.", "small"),
        ("A coefficient of 0.99 is close to zero.", "large"),  # shown 0.99: not small
        ("A coefficient of +0.09 is close to zero.", "small"),  # not as shown
        ("A coefficient of 0.090 is close to zero.", "small"),
        ("A coefficient of 0.09 is not close to zero.", "small"),
        ("A coefficient of 0.09 is close to zero dollars.", "small"),
        ("A p-value of 0.09 is close to zero.", "small"),
        ("A coefficient of 9 percent is close to zero.", "small"),
        ("Un coefficient de 0,12 est proche de zéro.", "small_fr"),
        ("Un coefficient de 0,09 n'est pas proche de zéro.", "small_fr"),
    ],
)
def test_of_a_number_near_misses_fail(text: str, result: str) -> None:
    results = {"small": corr_small(), "small_fr": corr_small("fr-CA"), "large": corr_large()}
    assert not ok(text, results[result])


@pytest.mark.parametrize(
    ("text", "locale"),
    [
        (
            "A strong correlation shows that the two values move together, not that one causes "
            "the other.",
            "en-CA",
        ),
        (
            "Correlation is not causation: the link shows how the two values move together, "
            "not why.",
            "en-CA",
        ),
        ("These two values rise together.", "en-CA"),
        ("Ces deux valeurs évoluent ensemble.", "fr-CA"),
    ],
)
def test_the_two_values_passes_for_a_correlation(text: str, locale: str) -> None:
    assert ok(text, corr_large(locale)), check_grounding([text], corr_large(locale)).problems


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("The two values add up to the total.", "total"),  # not a correlation
        ("The two values differ.", "duplicates"),
        ("The two values total 2 million.", "corr"),  # an amount attached
        ("The two hundred values move together.", "corr"),  # a wrong count
        ("Ces deux valeurs totalisent 2 millions.", "corr_fr"),
        ("The three values move together.", "corr"),
    ],
)
def test_the_two_values_near_misses_fail(text: str, result: str) -> None:
    results = {
        "total": total(),
        "compare": compare(),
        "duplicates": duplicates(),
        "corr": corr_large(),
        "corr_fr": corr_large("fr-CA"),
    }
    assert not ok(text, results[result])


def test_three_others_stays_rejected_for_s30() -> None:
    text = (
        "The table shows five repeated combinations. P1060 on 2025-06-01 occurs 4 times, P1075 "
        "on 2025-06-01 occurs 3 times, and three others occur 2 times each."
    )
    assert {p.kind for p in check_grounding([text], duplicates()).problems} == {"number_word"}


def test_two_on_a_comparison_was_already_allowed_by_its_structure() -> None:
    # compare_periods shows two values (period_a and period_b): "two" has been a structural
    # count there since step 5.1a, with or without the new nouns. Amounts still fail.
    assert ok("The two values differ.", compare())
    assert not ok("The two values total 2 million.", compare())


# ----- security review of the follow-up (2026-12-16) -----


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("A coefficient of 0.09 dollars is close to zero.", "small"),
        ("A coefficient of 0.09% is close to zero.", "small"),
        ("A coefficient of 0.09 and a p-value of 0.03 is close to zero.", "small"),
        ("The coefficient of 0.09 is shown; the p-value is close to zero.", "small"),
        ("A coefficient of 0,09 is close to zero.", "small"),  # en-CA shows 0.09
        ("Un coefficient de 0.09 est proche de zéro.", "small_fr"),  # fr-CA shows 0,09
        ("Never was a correlation of 0.09 close to zero.", "small"),  # L1
        ("Hardly a coefficient of 0.09 is close to zero.", "small"),
        ("The two values of 5 million move together.", "large"),
    ],
)
def test_follow_up_review_near_misses_fail(text: str, result: str) -> None:
    results = {"small": corr_small(), "small_fr": corr_small("fr-CA"), "large": corr_large()}
    assert not ok(text, results[result])


def test_le_coefficient_de_correlation_de_the_shown_value_passes() -> None:
    text = "Le coefficient de corrélation de 0,09 est proche de zéro."
    assert ok(text, corr_small("fr-CA")), check_grounding([text], corr_small("fr-CA")).problems
