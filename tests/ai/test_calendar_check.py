"""The calendar check (app/ai/calendar_check.py): replayed on handwritten English and French
drafts (tests/fixtures/calendar_drafts.json), with near misses for each rule."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from app.ai.calendar_check import CALENDAR, calendar_problems
from app.presentation.answer import StructuredAnswer
from app.presentation.derived import derivations_of
from app.presentation.format import present
from app.schemas.analysis import PresentedResult
from tests.analytics.helpers import call, dataset, from_csv
from tests.enrich_helpers import applied, both_steps, demo_enriched, settings_for, uploaded

CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "calendar_drafts.json"


@cache
def presented(dimension: str, locale: str) -> PresentedResult:
    version = demo_enriched()
    ctx = dataset(version.frame, version.columns)
    result = call(
        "group_by_dimension",
        ctx,
        metric={"agg": "sum", "column": "sales_amount"},
        dimension=dimension,
    )
    types = {c.column_name: c.inferred_type for c in version.columns}
    return present(result, locale, "CAD", types, derivations_of(version.columns))  # type: ignore[arg-type]


def answer(draft: dict[str, Any]) -> StructuredAnswer:
    return StructuredAnswer(
        headline=draft["headline"],
        details=draft["details"] or ["-"],
        caveats=draft["caveats"],
        explanation_source="ai",
    )


def corpus() -> list[tuple[str, str, bool, dict[str, Any]]]:
    cases = []
    for group in json.loads(CORPUS.read_text(encoding="utf-8"))["groups"]:
        result = group["result"]
        for good in group.get("good", []):
            cases.append((result["dimension"], result["locale"], True, good))
        for bad in group.get("bad", []):
            cases.append((result["dimension"], result["locale"], False, bad))
    return cases


def test_the_corpus_rejects_no_good_draft_and_every_bad_one() -> None:
    rejected_good, accepted_bad = [], []
    for dimension, locale, good, draft in corpus():
        problems = calendar_problems(answer(draft), presented(dimension, locale))
        if good and problems:
            rejected_good.append((draft["headline"], problems))
        if not good and not problems:
            accepted_bad.append((draft["headline"], draft["reason"]))
    goods = sum(1 for case in corpus() if case[2])
    bads = len(corpus()) - goods
    assert (goods, bads) == (20, 16)  # the corpus size the report quotes
    assert rejected_good == []
    assert accepted_bad == []


def test_every_problem_is_a_calendar_problem() -> None:
    draft = {"headline": "Holidays boost sales to $5,211.53.", "details": [], "caveats": []}
    problems = calendar_problems(answer(draft), presented("is_public_holiday", "en-CA"))
    assert {p.kind for p in problems} == {CALENDAR}
    assert {p.text for p in problems} == {"boost", "per day"}


@pytest.mark.parametrize(
    "headline",
    [
        "Holidays do not cause higher sales per day.",
        "Holidays are not what drives sales per day.",
        "Sales per day are not boosted on holidays.",
        "Les jours fériés ne provoquent pas de hausse des ventes par jour.",
        "This does not mean that holidays cause lower sales per day.",
        "Cela ne prouve pas que le jour lui-même cause la hausse par jour.",
    ],
)
def test_a_negated_cause_is_accepted(headline: str) -> None:
    draft = {"headline": headline, "details": [], "caveats": []}
    assert calendar_problems(answer(draft), presented("is_public_holiday", "en-CA")) == ()


@pytest.mark.parametrize(
    "headline",
    [
        "No, holidays caused lower sales per day.",  # "No," answers the question: no negation
        "Holidays were the cause of lower sales per day.",
        "Les jours fériés stimulent les ventes par jour.",
        "Weekends, not weekdays, drive the most sales per day.",  # "not" negates weekdays
    ],
)
def test_a_cause_after_a_leading_no_is_still_a_claim(headline: str) -> None:
    draft = {"headline": headline, "details": [], "caveats": []}
    assert calendar_problems(answer(draft), presented("is_public_holiday", "en-CA"))


def test_a_value_without_per_day_only_where_a_group_value_is_stated() -> None:
    result = presented("day_of_week", "en-CA")
    # A count of days is not a group value: no per day needed.
    fine = {"headline": "Saturday sells best per day.", "details": ["78 Saturdays."], "caveats": []}
    assert calendar_problems(answer(fine), result) == ()
    # Once per text is enough, not beside every number.
    once = {
        "headline": "Per day, Saturday leads with $6,905.30, Friday $6,303.12, Sunday $6,150.25.",
        "details": [],
        "caveats": [],
    }
    assert calendar_problems(answer(once), result) == ()


def test_words_in_labels_and_column_names_never_trip_the_check() -> None:
    """A category "USB drive" and a holiday "Boxing Day" are labels, not claims."""
    text = "day,category,sales\n" + "\n".join(
        f"2026-01-{d:02d},{'USB drive' if d % 2 else 'Cables'},{10 + d}" for d in range(1, 29)
    )
    base = uploaded(text.encode())
    columns = [
        c.model_copy(update={"confirmed_role": "date"}) if c.column_name == "day" else c
        for c in base.columns
    ]
    version = applied(
        type(base)(base.profiled, base.frame, columns),
        both_steps("day"),
        settings_for(),
    )
    ctx = dataset(version.frame, version.columns)
    types = {c.column_name: c.inferred_type for c in version.columns}
    by_day = call(
        "group_by_dimension",
        ctx,
        metric={"agg": "sum", "column": "sales"},
        dimension="day_of_week",
        filters=[{"column": "category", "op": "eq", "value": "USB drive"}],
    )
    result = present(by_day, "en-CA", "CAD", types, derivations_of(version.columns))
    draft = {
        "headline": "USB drive sales per day peak on one weekday.",
        "details": [],
        "caveats": [],
    }
    assert calendar_problems(answer(draft), result) == ()
    holidays = presented("holiday_name", "en-CA")
    boxing = {"headline": "Boxing Day sold the most per day.", "details": [], "caveats": []}
    assert calendar_problems(answer(boxing), holidays) == ()


def test_results_that_are_not_per_day_by_a_calendar_column_are_never_checked() -> None:
    ctx = from_csv("day,store,sales\n2026-01-01,A,10\n2026-01-02,B,20\n")
    result = present(
        call(
            "group_by_dimension", ctx, metric={"agg": "sum", "column": "sales"}, dimension="store"
        ),
        "en-CA",
        "CAD",
    )
    draft = {"headline": "Store B drives sales with $20.00.", "details": [], "caveats": []}
    assert calendar_problems(answer(draft), result) == ()
