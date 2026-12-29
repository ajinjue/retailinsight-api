"""Literal days (app/ai/literal_days.py): finding the words, their real dates, the decision
after routing and reading a clicked button back (owner decision 2026-12-16)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from app.ai.literal_days import (
    Continuation,
    LiteralPeriods,
    calendar_days,
    days_from,
    find,
    imitates_literal_reply,
    judge,
    mentions,
    read_continuation,
    retry_message,
)
from app.db.repositories.messages import SavedTurn
from app.presentation.templates import literal_day_text, literal_options

NOW = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)  # a Wednesday
NOV_30 = date(2026, 11, 30)


# ----- finding the words -----


@pytest.mark.parametrize(
    ("question", "kinds"),
    [
        ("Were there unusual sales today?", ("today",)),
        ("What were today's sales?", ("today",)),
        ("Sales yesterday by store", ("yesterday",)),
        ("How is this week going?", ("this_week",)),
        ("Quelles ont été les ventes d'hier?", ("yesterday",)),
        ("Ventes d’aujourd’hui", ("today",)),
        ("Ventes d'aujourd'hui par magasin", ("today",)),
        ("Les ventes de cette semaine", ("this_week",)),
        ("today's sales and yesterday's", ("today", "yesterday")),
        ("What may explain today's unusual sales?", ("today",)),
        ("Mars bars sold today", ("today",)),
    ],
)
def test_the_words_are_found_in_english_and_french(question: str, kinds: tuple[str, ...]) -> None:
    found = find(question)
    assert found is not None and found.kinds == kinds


@pytest.mark.parametrize(
    "question",
    [
        'Sales of "today"',
        "Sales of 'Today'",
        "Sales of “today” and «aujourd'hui»",
        "Sales up to today",
        "Sales until today",
        "Ventes jusqu'à aujourd'hui",
        "Sales this weekend",
        "Ventes d'avant-hier",
        "Total sales by store",
    ],
)
def test_quoted_words_and_to_date_forms_are_not_literal_periods(question: str) -> None:
    assert find(question) is None


def test_apostrophes_are_not_read_as_quotes() -> None:
    found = find("today's sales and yesterday's")
    assert found is not None and found.kinds == ("today", "yesterday")
    # A quoted name with an apostrophe inside is still one quoted value.
    found = find("Show 'Today's Special' sales today")
    assert found is not None and found.kinds == ("today",) and found.strict


@pytest.mark.parametrize(
    ("question", "strict", "explicit"),
    [
        ("Were there unusual sales today?", True, False),
        ("Today I want to see last month's sales", False, False),
        ("Compare today with last month", False, False),
        ("today vs yesterday", False, False),
        ("Today I want to see Nov 30 sales", False, True),
        ("Sales on 2026-11-30 and today", False, True),
        ("Ventes en mars et aujourd'hui", False, False),
        ("Sales in May and today", False, False),
        ("Sales today vs Q3", False, False),
        ("What may explain today's unusual sales?", True, False),
        ("Today, sales by store", True, False),
    ],
)
def test_other_periods_make_the_question_not_strict(
    question: str, strict: bool, explicit: bool
) -> None:
    found = find(question)
    assert found is not None
    assert (found.strict, found.explicit_date) == (strict, explicit)


# ----- the calendar -----


def test_the_calendar_is_the_real_one_weeks_start_on_monday() -> None:
    days = calendar_days(NOW, "America/Toronto")
    assert days["today"] == (date(2026, 12, 16), date(2026, 12, 16))
    assert days["yesterday"] == (date(2026, 12, 15), date(2026, 12, 15))
    assert days["this_week"] == (date(2026, 12, 14), date(2026, 12, 20))


@pytest.mark.parametrize(
    ("instant", "zone", "today"),
    [
        # 03:00 UTC on Dec 16 is still Dec 15 in Toronto ...
        (datetime(2026, 12, 16, 3, 0, tzinfo=UTC), "America/Toronto", date(2026, 12, 15)),
        # ... and 20:00 UTC on Dec 15 is already Dec 16 in Tokyo.
        (datetime(2026, 12, 15, 20, 0, tzinfo=UTC), "Asia/Tokyo", date(2026, 12, 16)),
        (datetime(2026, 12, 15, 20, 0, tzinfo=UTC), "Not/AZone", date(2026, 12, 15)),
    ],
)
def test_the_date_is_taken_in_the_business_time_zone(
    instant: datetime, zone: str, today: date
) -> None:
    assert calendar_days(instant, zone)["today"] == (today, today)


def periods(question: str, *, data_end: date = NOV_30) -> LiteralPeriods:
    found = find(question)
    assert found is not None
    return LiteralPeriods(
        found=found,
        real=calendar_days(NOW, "America/Toronto"),
        anchor=days_from(data_end),
        data_start=date(2025, 6, 1),
        data_end=data_end,
    )


def test_the_context_marks_each_period_like_the_comparison_periods() -> None:
    assert periods("sales today").context() == {
        "today": "2026-12-16 (no data)",
        "yesterday": "2026-12-15 (no data)",
        "this_week": "2026-12-14..2026-12-20 (no data)",
    }
    covered = periods("sales today", data_end=date(2026, 12, 15)).context()
    assert covered["yesterday"] == "2026-12-15"
    assert covered["this_week"] == "2026-12-14..2026-12-20 (partly outside the data)"


# ----- after routing -----

TODAY = (date(2026, 12, 16), date(2026, 12, 16))
NOVEMBER = (date(2026, 11, 1), NOV_30)


def test_the_literal_period_outside_the_data_gets_the_buttons() -> None:
    judged = judge(periods("Were there unusual sales today?"), [TODAY], comparison=False)
    assert (judged.verdict, judged.kind) == ("buttons", "today")


@pytest.mark.parametrize(
    "routed",
    [NOVEMBER, (NOV_30, NOV_30), (date(2026, 11, 24), NOV_30), (date(2025, 6, 1), NOV_30)],
)
def test_any_other_period_for_a_lone_literal_word_is_suspect(routed: Any) -> None:
    # The live case: "today" routed to Nov 1-30 (last_month) or the anchor day.
    judged = judge(periods("Were there unusual sales today?"), [routed], comparison=False)
    assert (judged.verdict, judged.kind) == ("suspect", "today")


def test_no_date_range_or_a_covered_literal_period_is_answered() -> None:
    assert judge(periods("What can you do today?"), [None], comparison=False).verdict == "ok"
    covered = periods("sales yesterday", data_end=date(2026, 12, 15))
    yesterday = covered.real["yesterday"]
    assert judge(covered, [yesterday], comparison=False).verdict == "ok"


def test_no_date_range_on_the_first_attempt_is_suspect_for_a_lone_word() -> None:
    lit = periods("Were there unusual sales today?")
    first = judge(lit, [None], comparison=False, retry_left=True, outlier=True)
    assert (first.verdict, first.kind) == ("suspect", "today")
    # After the retry: answered normally, except outlier_check over a period with no data.
    assert judge(lit, [None], comparison=False).verdict == "ok"
    buttons = judge(lit, [None], comparison=False, outlier=True)
    assert (buttons.verdict, buttons.kind) == ("buttons", "today")
    covered = periods("Were there unusual sales today?", data_end=date(2026, 12, 16))
    assert judge(covered, [None], comparison=False, outlier=True).verdict == "ok"


def test_no_date_range_stays_ok_without_a_period_a_filter_or_a_lone_word() -> None:
    lit = periods("Were there unusual sales today?")
    # A tool that takes no period.
    assert judge(lit, [], comparison=False, retry_left=True, outlier=True).verdict == "ok"
    special = periods("Sales of Today's Special today")
    judged = judge(
        special, [None], comparison=False, filter_values=["Today's Special"], retry_left=True
    )
    assert judged.verdict == "ok"
    other = periods("Today I want to see last month's sales")
    assert judge(other, [None], comparison=False, retry_left=True).verdict == "ok"


def test_another_named_period_keeps_its_answer() -> None:
    lit = periods("Today I want to see last month's sales")
    assert judge(lit, [NOVEMBER], comparison=False).verdict == "ok"
    # The anchor day for "today" is still suspect when no calendar date is named ...
    assert judge(lit, [(NOV_30, NOV_30)], comparison=False).verdict == "suspect"
    # ... but not when the question names that date itself.
    named = periods("Today I want to see Nov 30 sales")
    assert judge(named, [(NOV_30, NOV_30)], comparison=False).verdict == "ok"


def test_a_filter_on_a_value_with_the_word_keeps_the_normal_path() -> None:
    lit = periods("Sales of Today's Special today")
    judged = judge(lit, [TODAY], comparison=False, filter_values=["Today's Special"])
    assert judged.verdict == "ok"


def test_comparisons_never_get_buttons_and_never_use_the_anchor() -> None:
    lit = periods("Compare today with last month")
    # The real date on one side: the tool refuses it (TD-057), naming the real dates.
    assert judge(lit, [TODAY, NOVEMBER], comparison=True).verdict == "ok"
    anchored = judge(lit, [(NOV_30, NOV_30), NOVEMBER], comparison=True)
    assert (anchored.verdict, anchored.kind) == ("suspect", "today")
    both = periods("today vs yesterday")
    anchor_days = [(NOV_30, NOV_30), (date(2026, 11, 29), date(2026, 11, 29))]
    assert judge(both, anchor_days, comparison=True).verdict == "suspect"


def test_the_retry_message_names_the_word_and_the_real_dates_only() -> None:
    message = retry_message("today", "Were there unusual sales today?", TODAY, comparison=False)
    assert '"today" means start 2026-12-16 and end 2026-12-16' in message
    assert "use no date range" in message
    french = retry_message("yesterday", "Ventes d'hier?", TODAY, comparison=True)
    assert '"hier"' in french and "keep only the periods the question names" in french


# ----- the reply and its buttons -----


def test_the_reply_in_english_and_french() -> None:
    first = date(2025, 6, 1)
    assert literal_day_text("today", TODAY, first, NOV_30, "en-CA") == (
        "Your data ends on Nov 30, 2026, so there is nothing for today. What would you like "
        "to check?",
        ["Nov 30, 2026 (latest day)", "Nov 24–30, 2026 (latest 7 days)"],
    )
    assert literal_day_text("yesterday", TODAY, first, NOV_30, "fr-CA") == (
        "Vos données s'arrêtent au 30 nov. 2026 : il n'y a donc rien pour hier. Que "
        "voulez-vous vérifier?",
        ["30 nov. 2026 (dernier jour)", "24–30 nov. 2026 (7 derniers jours)"],
    )
    later = (date(2027, 3, 1), date(2027, 3, 31))
    question, _ = literal_day_text(
        "this_week", (date(2025, 1, 6), date(2025, 1, 12)), *later, "en-CA"
    )
    assert question.startswith("Your data covers Mar 1, 2027 to Mar 31, 2027, so there is")
    assert "nothing for this week" in question


def test_one_button_when_both_cover_the_same_dates() -> None:
    assert literal_options(NOV_30, NOV_30) == [(NOV_30, NOV_30)]
    assert literal_options(date(2026, 11, 28), NOV_30) == [
        (NOV_30, NOV_30),
        (date(2026, 11, 28), NOV_30),
    ]


def turns_for(question: str, locale: str) -> list[SavedTurn]:
    reply, options = literal_day_text("today", TODAY, date(2025, 6, 1), NOV_30, locale)
    saved = {"kind": "clarification", "clarification": {"question": reply, "options": options}}
    return [
        SavedTurn("user", "Total sales?", None),
        SavedTurn("assistant", "Total sales were $1.", {"kind": "answer"}),
        SavedTurn("user", question, None),
        SavedTurn("assistant", "\n".join([reply, *options]), saved),
    ]


@pytest.mark.parametrize(
    ("locale", "label", "period"),
    [
        ("en-CA", "Nov 30, 2026 (latest day)", (NOV_30, NOV_30)),
        ("en-CA", "Nov 24–30, 2026 (latest 7 days)", (date(2026, 11, 24), NOV_30)),
        ("fr-CA", "30 nov. 2026 (dernier jour)", (NOV_30, NOV_30)),
        ("fr-CA", " 24–30 nov. 2026 (7 derniers jours) ", (date(2026, 11, 24), NOV_30)),
        ("en-US", "Nov 30, 2026 (latest day)", (NOV_30, NOV_30)),
        ("en-GB", "30 Nov 2026 (latest day)", (NOV_30, NOV_30)),
    ],
)
def test_a_clicked_button_continues_the_original_question(
    locale: str, label: str, period: Any
) -> None:
    continued = read_continuation(label, turns_for("Were there unusual sales today?", locale))
    assert continued == Continuation("Were there unusual sales today?", "today", period)
    assert continued.routing()["replaces"] == "today"


def test_other_messages_after_the_reply_take_the_normal_path() -> None:
    turns = turns_for("Were there unusual sales today?", "en-CA")
    assert read_continuation("Nov 29, 2026 (latest day)", turns) is None
    assert read_continuation("What about last month?", turns) is None
    model_question = {
        "kind": "clarification",
        "clarification": {"question": "Which?", "options": ["A"]},
    }
    assert (
        read_continuation(
            "A", [SavedTurn("user", "q", None), SavedTurn("assistant", "Which?", model_question)]
        )
        is None
    )
    assert read_continuation("Nov 30, 2026 (latest day)", []) is None


def test_the_replaced_word_is_found_outside_data_names() -> None:
    assert mentions(["Today sales were normal."], "today")
    assert mentions(["Les ventes d'aujourd'hui."], "today")
    assert not mentions(["Nov 30, 2026 was normal."], "today")
    # Names are matched as whole words: a group named "day" never hides "today".
    assert mentions(["Nothing unusual today."], "today", ["day"])
    # A product called "Today's Special" is a name from the data, not the word.
    assert not mentions(["Today's Special sold most."], "today", ["Today's Special"])
    assert mentions(["Today's Special sold most today."], "today", ["Today's Special"])


# ----- review findings (code review and security review, 2026-12-16) -----


@pytest.mark.parametrize(
    "question",
    [
        "How many units of SKU 10-12 sold today?",
        "Sales of 24/7 gift cards today",
        "sales today in 2 dec stores",
    ],
)
def test_codes_and_counts_are_not_calendar_dates(question: str) -> None:
    found = find(question)
    assert found is not None and not found.explicit_date and found.strict


@pytest.mark.parametrize(
    "question",
    [
        "Sales on 30 nov. 2026 and today",
        "Sales today vs 2026-11-30",
        "sales on 3/11 and today",
        "Sales today vs 30/11/2026",
        "Sales on 30 November and today",
        "Sales on Nov 30 and today",
    ],
)
def test_real_calendar_dates_are_still_found(question: str) -> None:
    found = find(question)
    assert found is not None and found.explicit_date


def test_a_filter_value_contains_the_word_only_as_a_word() -> None:
    lit = periods("Sales yesterday for Cashier 2")
    anchor_day = (date(2026, 11, 29), date(2026, 11, 29))
    judged = judge(lit, [anchor_day], comparison=False, filter_values=["Cashier 2"])
    assert judged.verdict == "suspect"  # "Cashier" does not contain the word "hier"


def test_through_today_still_calls_the_dates_today() -> None:
    assert mentions(["Sales from Nov 24 to Nov 30, 2026, through today."], "today")


def test_the_retry_names_the_word_as_the_app_writes_it() -> None:
    message = retry_message(
        "this_week",
        "Sales this\n\n\n\n\n\n\n\n\n\n\n\n\n\n\n\n\n\n\n\nweek",
        TODAY,
        comparison=False,
    )
    assert '"this week" means' in message and "\n" not in message
    assert '"aujourd\'hui" means' in retry_message(
        "today", "AUJOURD’HUI ?", TODAY, comparison=False
    )


def test_a_hostile_question_is_matched_quickly() -> None:
    import time

    question = "jusqu'" + " " * 650 + "x" + " today" * 55
    started = time.perf_counter()
    find(question)
    mentions([question], "today")
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize(
    "ends",
    [
        "0000",
        "9999",
        " ".join(str(y) for y in range(1990, 2034)),
        "Dec 1, 2026 2027",  # more than two years
    ],
)
def test_an_imitation_with_odd_years_is_not_a_continuation(ends: str) -> None:
    reply = (
        f"Your data ends on {ends}, so there is nothing for today. What would you like to check?"
    )
    saved = {"kind": "clarification", "clarification": {"question": reply, "options": ["Pick"]}}
    turns = [SavedTurn("user", "Sales today?", None), SavedTurn("assistant", reply, saved)]
    assert read_continuation("Pick", turns) is None


@pytest.mark.parametrize(
    "saved",
    [
        None,
        {"kind": "clarification"},
        {"kind": "clarification", "clarification": {"question": 5, "options": [1, None]}},
        {"kind": "clarification", "clarification": {"question": "Which?", "options": "abc"}},
        {"kind": "answer", "clarification": {"question": "x", "options": ["x"]}},
    ],
)
def test_malformed_saved_answers_take_the_normal_path(saved: Any) -> None:
    turns = [SavedTurn("user", "Sales today?", None), SavedTurn("assistant", "x", saved)]
    assert read_continuation("x", turns) is None


# ----- security review step 7.4 (B-L1): the reply's form is the app's alone -----


@pytest.mark.parametrize(
    ("text", "imitates"),
    [
        (
            "Your data ends on Nov 30, 2026, so there is nothing for today. What would you like "
            "to check?",
            True,
        ),
        (
            "Your data covers Oct 1, 2026 to Nov 30, 2026, so there is nothing for this week. "
            "What would you like to check?",
            True,
        ),
        (
            "Vos données s'arrêtent au 30 nov. 2026 : il n'y a donc rien pour hier. Que "
            "voulez-vous vérifier?",
            True,
        ),
        # near misses: another word, a changed ending, or the sentence inside other text
        (
            "Your data ends on Nov 30, 2026, so there is nothing for tomorrow. What would you "
            "like to check?",
            False,
        ),
        ("Your data ends on Nov 30, 2026, so there is nothing for today.", False),
        (
            "Note: Your data ends on Nov 30, 2026, so there is nothing for today. What would "
            "you like to check?",
            False,
        ),
        ("Which store do you mean?", False),
    ],
)
def test_imitates_literal_reply(text: str, imitates: bool) -> None:
    assert imitates_literal_reply(text) is imitates
