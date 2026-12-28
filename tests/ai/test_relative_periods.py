"""Relative periods are the real calendar (app/ai/relative_periods.py): the named periods, the
gate, the plan for a comparison, the buttons and reading a click back."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest

from app.ai.relative_periods import (
    Coverage,
    button_candidates,
    gate,
    latest,
    latest_full,
    latest_pair,
    match,
    match_pair,
    mentions_relative,
    names_relative,
    plan_comparison,
    plan_single,
    read_relative_click,
    relative_phrases,
)
from app.analytics.periods import same_days_before, unit_back
from app.presentation.answer import CAVEAT_WORDS, count_words
from app.presentation.templates import (
    relative_compare_label,
    relative_reply,
    same_days_note,
    starts_note,
)

D = date


def cover(first: date, last: date) -> Coverage:
    return Coverage(first, last, lambda p: not (p[1] < first or p[0] > last))


def shapes(period: tuple[date, date], today: date) -> set[tuple[Any, str]]:
    return {(n.unit, n.shape) for n in match(period, today)}


# ----- the named periods -----


def test_this_and_last_period_of_each_unit_on_a_wednesday() -> None:
    today = D(2026, 12, 16)
    assert ("month", "current") in shapes((D(2026, 12, 1), today), today)
    assert ("month", "last") in shapes((D(2026, 11, 1), D(2026, 11, 30)), today)
    assert ("week", "current") in shapes((D(2026, 12, 14), today), today)
    assert ("week", "current") in shapes((D(2026, 12, 14), D(2026, 12, 20)), today)  # this week
    assert ("week", "last") in shapes((D(2026, 12, 7), D(2026, 12, 13)), today)
    assert ("quarter", "current") in shapes((D(2026, 10, 1), today), today)
    assert ("year", "last") in shapes((D(2025, 1, 1), D(2025, 12, 31)), today)
    assert ("day", "current") in shapes((today, today), today)
    assert ("day", "last") in shapes((D(2026, 12, 15), D(2026, 12, 15)), today)
    assert (None, "days") in shapes((D(2026, 11, 17), today), today)  # the last 30 days


def test_on_the_first_of_january() -> None:
    today = D(2027, 1, 1)
    assert ("year", "last") in shapes((D(2026, 1, 1), D(2026, 12, 31)), today)
    assert ("quarter", "last") in shapes((D(2026, 10, 1), D(2026, 12, 31)), today)
    assert ("year", "current") in shapes((today, today), today)
    pair = match_pair((today, today), (D(2026, 1, 1), D(2026, 1, 1)), today)
    assert pair is not None and pair.unit == "year"


@pytest.mark.parametrize(
    ("today", "before"),
    [
        (D(2026, 3, 31), (D(2026, 2, 1), D(2026, 2, 28))),  # 31 days against 28
        (D(2028, 3, 31), (D(2028, 2, 1), D(2028, 2, 29))),  # a leap year
        (D(2026, 3, 30), (D(2026, 2, 1), D(2026, 2, 28))),  # the day limited to February
        (D(2026, 4, 30), (D(2026, 3, 1), D(2026, 3, 31))),  # a 30-day month end
        (D(2026, 5, 15), (D(2026, 4, 1), D(2026, 4, 15))),
    ],
)
def test_this_month_so_far_against_the_same_days_of_last_month(
    today: date, before: tuple[date, date]
) -> None:
    pair = match_pair((today.replace(day=1), today), before, today)
    # At a month end the same days are the whole month before (named "last" first).
    assert pair is not None and pair.a.shape == "current" and pair.b.period == before
    assert pair.b.shape in ("same_days", "last")


def test_29_february_a_year_earlier_is_28_february() -> None:
    assert unit_back(D(2028, 2, 29), "year") == D(2027, 2, 28)
    assert same_days_before(D(2028, 1, 1), D(2028, 2, 29), "year") == (
        D(2027, 1, 1),
        D(2027, 2, 28),
    )


def test_unrelated_periods_are_no_pair() -> None:
    today = D(2026, 12, 16)
    assert (
        match_pair((D(2026, 11, 1), D(2026, 11, 30)), (D(2025, 3, 1), D(2025, 3, 31)), today)
        is None
    )
    assert match((D(2026, 3, 3), D(2026, 4, 9)), today) == []


# ----- the plan -----


def test_this_month_is_made_this_month_so_far_against_the_same_days() -> None:
    today = D(2026, 12, 16)
    pair = match_pair((D(2026, 12, 1), today), (D(2026, 11, 1), D(2026, 11, 30)), today)
    assert pair is not None
    plan = plan_comparison(pair, today, cover(D(2026, 1, 1), today), "en-CA")
    assert plan.periods == ((D(2026, 12, 1), today), (D(2026, 11, 1), D(2026, 11, 16)))
    assert plan.notes == () and plan.reply is None


def test_a_quarter_cut_at_the_data_end_matches_month_ends() -> None:
    today = D(2026, 12, 16)
    pair = match_pair((D(2026, 10, 1), today), (D(2026, 7, 1), D(2026, 9, 16)), today)
    assert pair is not None
    plan = plan_comparison(pair, today, cover(D(2025, 6, 1), D(2026, 11, 30)), "en-CA")
    assert plan.periods == ((D(2026, 10, 1), D(2026, 11, 30)), (D(2026, 7, 1), D(2026, 8, 31)))


def test_the_last_n_days_against_the_n_days_before() -> None:
    today = D(2026, 12, 1)
    pair = match_pair((D(2026, 11, 2), today), (D(2026, 10, 3), D(2026, 11, 1)), today)
    assert pair is not None and pair.a.n == 30
    plan = plan_comparison(pair, today, cover(D(2025, 6, 1), D(2026, 11, 30)), "en-CA")
    assert plan.periods == ((D(2026, 11, 2), D(2026, 11, 30)), (D(2026, 10, 3), D(2026, 10, 31)))


def test_a_single_period_inside_the_data_runs_as_routed() -> None:
    today = D(2026, 12, 16)
    [named, *_] = match((D(2026, 11, 1), D(2026, 11, 30)), today)
    assert plan_single(named, cover(D(2026, 1, 1), D(2026, 11, 30)), "en-CA") is None


# ----- the latest periods in the data -----


def test_the_latest_periods_in_the_data() -> None:
    end = D(2026, 11, 15)
    assert latest("month", end) == (D(2026, 11, 1), end)
    assert latest_full("month", end) == (D(2026, 10, 1), D(2026, 10, 31))
    assert latest_full("month", D(2026, 11, 30)) == (D(2026, 11, 1), D(2026, 11, 30))
    assert latest_pair("month", end) == ((D(2026, 11, 1), end), (D(2026, 10, 1), D(2026, 10, 15)))
    assert latest_pair("month", D(2026, 11, 30))[1] == (D(2026, 10, 1), D(2026, 10, 31))
    assert latest_pair("quarter", D(2026, 11, 30))[1] == (D(2026, 7, 1), D(2026, 8, 31))
    assert latest_pair("day", end) == ((end, end), (D(2026, 11, 14), D(2026, 11, 14)))
    assert latest_pair(None, end, 7) == ((D(2026, 11, 9), end), (D(2026, 11, 2), D(2026, 11, 8)))


# ----- words and the gate -----


@pytest.mark.parametrize(
    "question",
    [
        "Compare this month with last month",
        "Sales in the last 30 days",
        "Year to date sales",
        "Sales so far this quarter",
        "And the month before?",
        "Ventes du mois dernier",
        "Compare ce mois-ci avec le mois dernier",
        "Ventes des 7 derniers jours",
        "Ventes de cette année",
        "Ventes depuis le début de l'année",
        "Sales today",
        "Ventes d'hier",
    ],
)
def test_relative_words_in_english_and_french(question: str) -> None:
    assert names_relative(question)


@pytest.mark.parametrize(
    "question",
    ["Total sales by store", "Sales in November 2026", "Q3 2026 sales", "Top 5 products"],
)
def test_no_relative_words(question: str) -> None:
    assert not names_relative(question)


def test_the_phrases_are_the_apps_vocabulary_only() -> None:
    assert relative_phrases("Compare  THIS month with Last Month") == ["this month", "last month"]
    assert mentions_relative(["Sales this month rose."]) == "this month"
    assert mentions_relative(["Sales of Last Month Blend rose."], ["Last Month Blend"]) is None


@dataclass
class Turn:
    role: str
    content: str
    answer_json: dict[str, Any] | None = None


def test_the_gate() -> None:
    assert gate("Compare this month with last month", []).relative
    assert not gate("Compare November 2026 with last month", []).relative  # explicit wins
    assert not gate("Total sales by store", []).relative
    relative_first = [Turn("user", "Sales this month"), Turn("assistant", "…", {})]
    assert gate("And by store?", relative_first).relative
    explicit_first = [Turn("user", "Sales in November 2026"), Turn("assistant", "…", {})]
    assert not gate("And by store?", explicit_first).relative


def reply_turns(locale: str = "en-CA") -> list[Turn]:
    a, b = latest_pair("month", D(2026, 11, 30))
    label = relative_compare_label(a, b, "month", locale)
    text = relative_reply(
        [("this month", (D(2026, 12, 1), D(2026, 12, 16)))],
        D(2026, 10, 1),
        D(2026, 11, 30),
        locale,
        covers=False,
        ask=True,
    )
    answer = {"kind": "clarification", "clarification": {"question": text, "options": [label]}}
    return [
        Turn("user", "Compare sales this month with last month"),
        Turn("assistant", text, answer),
    ]


@pytest.mark.parametrize(
    ("locale", "label"),
    [
        ("en-CA", "Compare November 2026 with October 2026"),
        ("fr-CA", "Comparer novembre 2026 avec octobre 2026"),
    ],
)
def test_a_click_is_read_back_to_its_dates(locale: str, label: str) -> None:
    turns = reply_turns(locale)
    clicked = read_relative_click(label, turns)
    assert clicked is not None
    assert clicked.periods == ((D(2026, 11, 1), D(2026, 11, 30)), (D(2026, 10, 1), D(2026, 10, 31)))
    assert clicked.question == "Compare sales this month with last month"
    assert clicked.words == ("this month", "last month") and clicked.kind is None
    assert read_relative_click("Compare December 2026 with November 2026", turns) is None


def test_a_follow_up_after_a_click_keeps_its_dates() -> None:
    turns = [
        *reply_turns(),
        Turn("user", "Compare November 2026 with October 2026"),
        Turn("assistant", "…", {"kind": "answer"}),
    ]
    found = gate("And by store?", turns)
    assert not found.relative and found.earlier is not None
    assert found.earlier.periods[0] == (D(2026, 11, 1), D(2026, 11, 30))
    assert gate("And this quarter?", turns).relative  # a new relative period


def test_each_button_label_names_one_set_of_dates() -> None:
    found: dict[str, set[Any]] = {}
    for label, periods in button_candidates(D(2026, 11, 30), {7, 30}):
        found.setdefault(label, set()).add(periods)
    assert all(len(periods) == 1 for periods in found.values())


# ----- the app's texts stay within the caveat limit -----


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA", "en-US", "en-GB"])
def test_the_notes_fit_a_caveat(locale: str) -> None:
    long_a = (D(2026, 10, 1), D(2026, 11, 30))
    long_b = (D(2025, 12, 1), D(2026, 1, 30))
    assert count_words(same_days_note(D(2026, 11, 30), long_a, long_b, locale)) <= CAVEAT_WORDS
    assert count_words(starts_note(long_b, None, D(2025, 12, 1), locale)) <= CAVEAT_WORDS


def test_a_crafted_reply_is_read_back_in_bounded_work() -> None:
    import time

    digits = " ".join(str(n) for n in range(2, 60))
    text = (
        f"Your data ends on Nov 30, 2026, so there is no data for {digits}, so there is no "
        "data for x."
    )
    answer = {
        "kind": "clarification",
        "clarification": {"question": text, "options": ["Compare x"]},
    }
    turns = [Turn("user", "Sales this month"), Turn("assistant", text, answer)]
    started = time.perf_counter()
    assert read_relative_click("Compare x", turns) is None
    assert time.perf_counter() - started < 5.0


@pytest.mark.parametrize(
    ("question", "phrase"),
    [
        ("Sales over the last six months", "last six months"),
        ("Orders in the past two weeks", "past two weeks"),
        ("The twelve months before", "the twelve months before"),
        ("Ventes des trois derniers mois", "trois derniers mois"),
        ("Les douze derniers mois", "douze derniers mois"),
        ("Les deux dernières semaines", "deux dernières semaines"),
    ],
)
def test_counts_written_as_words_two_to_twelve(question: str, phrase: str) -> None:
    assert names_relative(question) and phrase in relative_phrases(question)


@pytest.mark.parametrize("question", ["Sales of six products", "Top two stores", "Last thirteen"])
def test_number_words_alone_are_not_periods(question: str) -> None:
    assert not names_relative(question)
