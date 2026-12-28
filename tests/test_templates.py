"""Templated answers: every tool, every locale, within the limits and always grounded."""

from __future__ import annotations

from typing import Any

import pytest

from app.ai.grounding import check_grounding
from app.presentation.answer import StructuredAnswer
from app.presentation.format import present
from app.presentation.templates import templated_answer
from tests.analytics.helpers import call, demo, from_csv, small

SALES = {"column": "sales_amount", "agg": "sum"}
LOCALES = ["en-CA", "fr-CA", "en-US", "en-GB"]
CASES: list[tuple[str, dict[str, Any]]] = [
    ("aggregate_metric", {"metric": SALES, "date_range": {"preset": "year_to_date"}}),
    ("aggregate_metric", {"metric": {"column": "transaction_date", "agg": "max"}}),
    ("group_by_dimension", {"metric": SALES, "dimension": "category"}),
    ("group_by_dimension", {"metric": SALES, "dimension": "product_name"}),  # truncated list
    ("top_bottom_n", {"metric": SALES, "dimension": "product_name", "n": 7}),
    ("time_series_summary", {"metric": SALES, "grain": "week"}),
    ("compare_periods", {"metric": SALES, "period_a": {"preset": "last_month"},
                         "period_b": {"preset": "last_quarter"}, "dimension": "store_location"}),
    ("correlation_check", {"x": "unit_price", "y": "quantity"}),
    ("outlier_check", {"metric": SALES, "grain": "week"}),
    ("outlier_check", {"metric": SALES, "dimension": "store_location"}),  # too few values
    ("missingness_report", {}),
    ("duplicate_report", {"subset": ["product_id", "transaction_date"]}),
    ("dataset_overview", {}),
]  # fmt: skip


def _check(answer: StructuredAnswer, result: Any) -> None:
    assert answer.explanation_source == "template"
    StructuredAnswer.model_validate(answer.model_dump())  # the limits hold
    report = check_grounding(answer.texts(), result)
    assert report.ok, report.problems


@pytest.mark.parametrize("currency", ["CAD", "XAF", "XOF"])
@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize(
    ("tool", "arguments"), CASES, ids=[f"{c[0]}-{i}" for i, c in enumerate(CASES)]
)
def test_every_tool_has_a_grounded_template_within_the_limits(
    tool: str, arguments: dict[str, Any], locale: str, currency: str
) -> None:
    result = present(call(tool, demo(), **arguments), locale, currency)  # type: ignore[arg-type]
    _check(templated_answer(result), result)


@pytest.mark.parametrize("locale", LOCALES)
def test_an_empty_result_has_a_template(locale: str) -> None:
    result = call(
        "aggregate_metric",
        small(),
        metric={"column": "sales", "agg": "mean"},
        filters=[{"column": "store", "op": "eq", "value": "Z"}],
    )
    presented = present(result, locale, "CAD")  # type: ignore[arg-type]
    answer = templated_answer(presented)
    _check(answer, presented)
    assert len(answer.details) >= 1


def test_the_language_follows_the_locale() -> None:
    result = call("aggregate_metric", demo(), metric=SALES)
    assert templated_answer(present(result, "fr-CA", "CAD")).headline.startswith("Total de ")
    assert templated_answer(present(result, "en-GB", "CAD")).headline.startswith("Total ")


def test_warnings_become_caveats() -> None:
    result = call("correlation_check", demo(), x="unit_price", y="quantity")
    answer = templated_answer(present(result, "en-CA", "CAD"))
    assert "does not show that one causes the other" in answer.caveats[0]


def test_long_or_numbered_labels_are_used_whole_or_replaced_never_cut() -> None:
    long_name = "Extra " * 30 + "Long Product 2m"
    csv = (
        f"day,product,sales\n2026-01-05,{long_name.strip()},12.50\n2026-01-06,USB-C Cable 2m,7.25\n"
    )
    ctx = from_csv(csv, roles={"sales": "revenue", "day": "date", "product": "product"})
    for n, expected in ((1, "the first group"), (2, None)):
        result = present(
            call(
                "top_bottom_n",
                ctx,
                metric={"column": "sales", "agg": "sum"},
                dimension="product",
                n=n,
                direction="top" if n == 1 else "bottom",
            ),
            "en-CA",
            "CAD",
        )
        answer = templated_answer(result)
        _check(answer, result)
        if expected:
            assert expected in answer.headline
        else:
            assert "USB-C Cable 2m" in answer.headline


def test_labels_are_cleaned_of_bidi_and_zero_width_characters() -> None:
    csv = "day,product,sales\n2026-01-05,Mug\u202e\u200bgum,12.50\n"
    ctx = from_csv(csv, roles={"sales": "revenue", "day": "date", "product": "product"})
    result = present(
        call("top_bottom_n", ctx, metric={"column": "sales", "agg": "sum"}, dimension="product"),
        "en-CA",
        "CAD",
    )
    answer = templated_answer(result)
    assert "\u202e" not in answer.headline and "\u200b" not in answer.headline
    assert "Muggum" in answer.headline


def test_a_label_over_60_characters_is_replaced_never_shortened() -> None:
    long_label = "LongProductNameXXXXXXXXXXXX 2500 YYYYYYYYYYYYYYYYYYYYYYYYYYYYYYY"
    assert len(long_label) > 60
    csv = f"day,product,sales\n2026-01-05,{long_label},12.50\n"
    ctx = from_csv(csv, roles={"sales": "revenue", "day": "date", "product": "product"})
    result = present(
        call("top_bottom_n", ctx, metric={"column": "sales", "agg": "sum"}, dimension="product"),
        "en-CA",
        "CAD",
    )
    answer = templated_answer(result)
    assert "the first group" in answer.headline
    assert "2500" not in answer.headline and "…" not in answer.headline


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize(
    ("direction", "english", "french"),
    [("top", "is highest for", "la plus élevée"), ("bottom", "is lowest for", "la plus faible")],
)
def test_a_one_group_answer_states_the_group_and_its_value(
    locale: str, direction: str, english: str, french: str
) -> None:
    """ "Which store has the highest sales?" is top_bottom_n with n 1: the headline names the
    store and its value and says highest or lowest, never "top 1" or "ranks first"."""
    arguments = {"metric": SALES, "dimension": "store_location", "n": 1, "direction": direction}
    result = present(call("top_bottom_n", demo(), **arguments), locale, "CAD")  # type: ignore[arg-type]
    answer = templated_answer(result)
    _check(answer, result)
    assert result.display.table is not None
    key, value = (result.display.table.rows[0][result.display.table.columns.index(c)]
                  for c in ("key", "value"))  # fmt: skip
    assert key in answer.headline and value in answer.headline
    assert (french if locale.startswith("fr") else english) in answer.headline
    for avoided in ("top 1", "bottom 1", "ranks first", "est premier"):
        assert avoided not in answer.headline.lower()
    assert len(answer.details) <= 2


def test_a_two_group_answer_keeps_the_ranks_first_wording() -> None:
    arguments = {"metric": SALES, "dimension": "store_location", "n": 2}
    answer = templated_answer(present(call("top_bottom_n", demo(), **arguments), "en-CA", "CAD"))
    assert "ranks first" in answer.headline
