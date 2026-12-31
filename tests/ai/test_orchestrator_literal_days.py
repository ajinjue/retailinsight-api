""" "Today", "yesterday" and "this week" through the question flow (owner decision 2026-12-16).

The fake API answers at the network edge; the clock is pinned. The data covers 2026-10-01 to
2026-11-30 (a Monday), like the demo data's end; the real "today" is 2026-12-16.
"""

from __future__ import annotations

import dataclasses
import json
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.ai.orchestrator import QuestionJob, answer_question
from app.questions.slots import SlotPool
from app.questions.store import QuestionRequest
from tests.ai.fakes import error_response
from tests.ai.test_orchestrator import USER, draft, routed, said
from tests.ai.test_orchestrator import world_factory as world_factory  # noqa: F401 - fixture
from tests.questions.helpers import message_rows

DEC_16 = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
LIVE = "Were there unusual sales today?"
OUTLIER = {"metric": "sales_amount", "agg": "sum", "grain": "day"}
TODAY = {**OUTLIER, "start": "2026-12-16", "end": "2026-12-16"}
NOVEMBER = {**OUTLIER, "start": "2026-11-01", "end": "2026-11-30"}
LAST_MONTH = {**OUTLIER, "preset": "last_month"}
NOV_30 = {**OUTLIER, "start": "2026-11-30", "end": "2026-11-30"}
REPLY = {
    "en-CA": (
        "Your data ends on Nov 30, 2026, so there is nothing for {word}. What would you like "
        "to check?",
        ["Nov 30, 2026 (latest day)", "Nov 24–30, 2026 (latest 7 days)"],
    ),
    "fr-CA": (
        "Vos données s'arrêtent au 30 nov. 2026 : il n'y a donc rien pour {word}. Que "
        "voulez-vous vérifier?",
        ["30 nov. 2026 (dernier jour)", "24–30 nov. 2026 (7 derniers jours)"],
    ),
}
AMOUNT = re.compile(r"\$|%|\d[.,]\d{2}(?!\d)")


def daily_csv(start: date = date(2026, 10, 1), end: date = date(2026, 11, 30)) -> str:
    lines = ["order_date,store,sales_amount,product"]
    day, i = start, 0
    while day <= end:
        amount = 900 if day == date(2026, 11, 27) else 100 + (i * 37) % 50
        lines.append(f"{day.isoformat()},North,{amount}.00,Today's Special")
        day += timedelta(days=1)
        i += 1
    return "\n".join(lines) + "\n"


CSV = daily_csv()


def world(factory: Any, responses: list[Any], *, now: datetime = DEC_16, **kwargs: Any) -> Any:
    w = factory(responses, csv=kwargs.pop("csv", CSV), **kwargs)
    w.deps = dataclasses.replace(w.deps, clock=lambda: now)
    return w


def set_locale(w: Any, locale: str, zone: str = "America/Toronto") -> None:
    w.db.state.business[USER] = (zone, locale, "CAD")


def ask_as(w: Any, req: QuestionRequest) -> Any:
    claimed = w.deps.store.claim(req, SlotPool(4))
    if claimed.kind == "answered":
        return claimed.answer
    job = QuestionJob(req, claimed.claim, claimed.dataset_id, w.time.deadline(100.0))
    return answer_question(job, w.deps, w.stages.append)


def routing_context(w: Any, index: int = 0) -> str:
    return str(w.api.requests[index]["messages"][0]["content"])


def assert_buttons(body: dict[str, Any], locale: str = "en-CA", word: str = "today") -> None:
    question, options = REPLY[locale]
    assert body["kind"] == "clarification"
    assert body["clarification"] == {"question": question.format(word=word), "options": options}
    assert body["answer"] is None and body["result"] is None
    assert not AMOUNT.search(json.dumps(body["clarification"], ensure_ascii=False))


# ----- the live case: never an answer about November -----


@pytest.mark.parametrize("first", [LAST_MONTH, NOVEMBER, NOV_30])
def test_the_live_case_ends_in_the_buttons_never_in_an_answer_about_november(
    world_factory: Any, first: dict[str, Any]
) -> None:
    # Routing chose November (last_month or explicit dates) or the anchor day, twice.
    w = world(world_factory, [routed("outlier_check", first), routed("outlier_check", first)])
    outcome, _ = w.ask(LIVE)
    assert outcome.error is None
    assert_buttons(outcome.response)
    assert len(w.api.requests) == 2  # routing and its one retry: no analysis, no explanation
    retry = w.api.requests[1]["messages"][2]["content"][0]
    assert retry["is_error"] is True
    assert '"today" means start 2026-12-16 and end 2026-12-16' in retry["content"]
    [run] = w.runs()
    assert (run["tool_name"], run["status"]) == ("outlier_check", "clarification")
    assert run["result_json"] is None and run["validation_retries"] == 1
    assert "calculating" not in w.stages


def test_the_real_date_after_the_retry_gets_the_buttons(world_factory: Any) -> None:
    w = world(world_factory, [routed("outlier_check", LAST_MONTH), routed("outlier_check", TODAY)])
    outcome, _ = w.ask(LIVE)
    assert_buttons(outcome.response)
    assert len(w.api.requests) == 2


def test_the_real_date_at_once_gets_the_buttons_with_one_call(world_factory: Any) -> None:
    w = world(world_factory, [routed("outlier_check", TODAY)])
    outcome, _ = w.ask(LIVE)
    assert_buttons(outcome.response)
    assert len(w.api.requests) == 1
    context = routing_context(w)
    assert '"calendar_days":{"today":"2026-12-16 (no data)"' in context
    assert '"yesterday":"2026-12-15 (no data)"' in context
    assert '"this_week":"2026-12-14..2026-12-20 (no data)"' in context


@pytest.mark.parametrize(
    ("locale", "question", "word", "dates"),
    [
        ("en-CA", "Sales yesterday?", "yesterday", ("2026-12-15", "2026-12-15")),
        ("en-CA", "Total sales this week", "this week", ("2026-12-14", "2026-12-20")),
        ("fr-CA", "Les ventes d'aujourd'hui?", "aujourd'hui", ("2026-12-16", "2026-12-16")),
        ("fr-CA", "Quelles ont été les ventes d'hier?", "hier", ("2026-12-15", "2026-12-15")),
        ("fr-CA", "Ventes de cette semaine", "cette semaine", ("2026-12-14", "2026-12-20")),
    ],
)
def test_each_word_in_both_languages(
    world_factory: Any, locale: str, question: str, word: str, dates: tuple[str, str]
) -> None:
    args = {"metric": "sales_amount", "agg": "sum", "start": dates[0], "end": dates[1]}
    w = world(world_factory, [routed("aggregate_metric", args)])
    set_locale(w, locale)
    outcome, _ = w.ask(question)
    assert_buttons(outcome.response, locale, word)
    saved = message_rows(w.db, role="assistant")[0]
    assert saved["answer_json"] == outcome.response


def test_the_business_time_zone_decides_the_date(world_factory: Any) -> None:
    # 03:00 UTC on Dec 1 is still Nov 30 in Toronto: today is in the data, so it is answered.
    w = world(
        world_factory,
        [
            routed(
                "aggregate_metric",
                {
                    "metric": "sales_amount",
                    "agg": "sum",
                    "start": "2026-11-30",
                    "end": "2026-11-30",
                },
            ),
            draft("Sales on Nov 30, 2026 are shown."),
        ],
        now=datetime(2026, 12, 1, 3, 0, tzinfo=UTC),
    )
    outcome, _ = w.ask("Total sales today")
    assert '"today":"2026-11-30"' in routing_context(w)
    assert outcome.response["kind"] == "answer"
    # The same instant in Tokyo is Dec 1: outside the data.
    w = world(
        world_factory,
        [
            routed(
                "aggregate_metric",
                {
                    "metric": "sales_amount",
                    "agg": "sum",
                    "start": "2026-12-01",
                    "end": "2026-12-01",
                },
            )
        ],
        now=datetime(2026, 12, 1, 3, 0, tzinfo=UTC),
    )
    set_locale(w, "en-CA", "Asia/Tokyo")
    outcome, _ = w.ask("Total sales today")
    assert_buttons(outcome.response)


# ----- the data covers the period -----


def test_today_inside_the_data_is_answered(world_factory: Any) -> None:
    args = {"metric": "sales_amount", "agg": "sum", "start": "2026-11-30", "end": "2026-11-30"}
    w = world(
        world_factory,
        [routed("aggregate_metric", args), draft("Sales on Nov 30, 2026 are shown.")],
        now=datetime(2026, 11, 30, 18, 0, tzinfo=UTC),
    )
    outcome, _ = w.ask("What were sales today?")
    body = outcome.response
    assert body["kind"] == "answer" and body["explanation_source"] == "ai"
    assert body["result"]["date_range"]["start"] == "2026-11-30"
    assert '"today":"2026-11-30"' in routing_context(w)


def test_yesterday_inside_the_data_is_answered(world_factory: Any) -> None:
    args = {"metric": "sales_amount", "agg": "sum", "start": "2026-11-29", "end": "2026-11-29"}
    w = world(
        world_factory,
        [routed("aggregate_metric", args), draft("Sales on Nov 29, 2026 are shown.")],
        now=datetime(2026, 11, 30, 18, 0, tzinfo=UTC),
    )
    outcome, _ = w.ask("Sales yesterday?")
    assert outcome.response["kind"] == "answer"


def test_a_week_only_partly_in_the_data_is_answered_and_marked_partial(
    world_factory: Any,
) -> None:
    # Wednesday Dec 2: the week is Nov 30 - Dec 6; the data has Nov 30 only.
    args = {"metric": "sales_amount", "agg": "sum", "start": "2026-11-30", "end": "2026-12-06"}
    w = world(
        world_factory,
        [routed("aggregate_metric", args), draft("Sales this week so far are shown.")],
        now=datetime(2026, 12, 2, 15, 0, tzinfo=UTC),
    )
    outcome, _ = w.ask("Total sales this week")
    body = outcome.response
    assert '"this_week":"2026-11-30..2026-12-06 (partly outside the data)"' in routing_context(w)
    assert body["kind"] == "answer"
    assert [x["code"] for x in body["result"]["warnings"]] == ["partial_period"]
    explanation = w.api.requests[1]["messages"][0]["content"]
    assert '"code":"partial_period"' in explanation


# ----- the word is not the period asked about -----


@pytest.mark.parametrize(
    ("question", "reply"),
    [
        (
            "What's the weather today?",
            routed(
                "report_unsupported",
                {"reason": "No weather data.", "missing_fields": [], "suggested_alternative": ""},
            ),
        ),
        (
            "What can you do today?",
            routed(
                "ask_clarification", {"question": "Which analysis would you like?", "options": []}
            ),
        ),
        ("What is today's date?", said("I can only analyse your dataset.")),
    ],
)
def test_general_questions_keep_their_normal_reply(
    world_factory: Any, question: str, reply: Any
) -> None:
    w = world(world_factory, [reply, said("Still only the dataset.")])
    outcome, _ = w.ask(question)
    assert outcome.response["kind"] in ("unsupported", "clarification")
    assert "Your data ends" not in json.dumps(outcome.response)


def test_today_with_another_period_is_answered_for_that_period(world_factory: Any) -> None:
    args = {"metric": "sales_amount", "agg": "sum", "preset": "last_month"}
    w = world(
        world_factory,
        [routed("aggregate_metric", args), draft("Sales in November are shown.")],
    )
    outcome, _ = w.ask("Today I want to see last month's sales")
    assert outcome.response["kind"] == "answer"
    assert len(w.api.requests) == 2  # no retry


def test_a_lone_word_that_is_not_the_period_is_answered_with_no_date_range(
    world_factory: Any,
) -> None:
    by_store = {"metric": "sales_amount", "agg": "sum", "dimension": "store"}
    w = world(
        world_factory,
        [
            routed("group_by_dimension", {**by_store, "preset": "full"}),
            routed("group_by_dimension", by_store),
            draft("North sold the most."),
        ],
    )
    outcome, _ = w.ask("Today I want to see total sales by store")
    assert outcome.response["kind"] == "answer"
    assert outcome.response["result"]["tool_name"] == "group_by_dimension"


# ----- no date range (owner review, 2026-12-17) -----

NO_RANGE = OUTLIER  # outlier_check by day over no date range: the whole data
BY_STORE = {"metric": "sales_amount", "agg": "sum", "dimension": "store"}


def test_no_range_then_the_real_dates_gets_the_buttons(world_factory: Any) -> None:
    w = world(world_factory, [routed("outlier_check", NO_RANGE), routed("outlier_check", TODAY)])
    outcome, _ = w.ask(LIVE)
    assert_buttons(outcome.response)
    assert len(w.api.requests) == 2
    retry = w.api.requests[1]["messages"][2]["content"][0]
    assert retry["is_error"] is True
    assert '"today" means start 2026-12-16 and end 2026-12-16' in retry["content"]


def test_no_range_twice_for_outlier_check_gets_the_buttons(world_factory: Any) -> None:
    w = world(world_factory, [routed("outlier_check", NO_RANGE), routed("outlier_check", NO_RANGE)])
    outcome, _ = w.ask(LIVE)
    assert_buttons(outcome.response)
    assert len(w.api.requests) == 2  # never an answer about the whole data
    [run] = w.runs()
    assert (run["status"], run["validation_retries"]) == ("clarification", 1)
    assert "calculating" not in w.stages


def test_no_range_twice_for_total_sales_by_store_is_answered(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            routed("group_by_dimension", BY_STORE),
            routed("group_by_dimension", BY_STORE),
            draft("North sold the most."),
        ],
    )
    outcome, _ = w.ask("Today I want to see total sales by store")
    assert outcome.response["kind"] == "answer"
    assert outcome.response["result"]["tool_name"] == "group_by_dimension"
    assert len(w.api.requests) == 3  # routing, its retry, the explanation


NOV_30_NOW = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)  # the data covers today


def test_data_covering_today_no_range_then_the_real_dates_is_answered(
    world_factory: Any,
) -> None:
    w = world(
        world_factory,
        [routed("outlier_check", NO_RANGE), routed("outlier_check", NOV_30), said("unused")],
        now=NOV_30_NOW,
    )
    outcome, _ = w.ask(LIVE)
    body = outcome.response
    assert body["kind"] == "answer"
    assert body["result"]["data"]["focus"]["start"] == "2026-11-30"


def test_data_covering_today_no_range_twice_is_answered_normally(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            routed("outlier_check", NO_RANGE),
            routed("outlier_check", NO_RANGE),
            draft("One unusual day is shown."),
        ],
        now=NOV_30_NOW,
    )
    outcome, _ = w.ask(LIVE)
    assert outcome.response["kind"] == "answer"
    assert "focus" not in outcome.response["result"]["data"]


def test_data_covering_today_no_range_twice_by_store_is_answered(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            routed("group_by_dimension", BY_STORE),
            routed("group_by_dimension", BY_STORE),
            draft("North sold the most."),
        ],
        now=NOV_30_NOW,
    )
    outcome, _ = w.ask("Today I want to see total sales by store")
    assert outcome.response["kind"] == "answer"


def test_a_filter_on_a_product_named_with_the_word_keeps_the_normal_path(
    world_factory: Any,
) -> None:
    args = {
        "metric": "sales_amount",
        "agg": "sum",
        "start": "2026-12-16",
        "end": "2026-12-16",
        "filters": [{"column": "product", "op": "eq", "values": ["Today's Special"]}],
    }
    w = world(world_factory, [routed("aggregate_metric", args)])
    outcome, _ = w.ask("Sales of Today's Special today")
    # Not the literal-day buttons (the filter names the word), but "today" is still the real
    # calendar: the relative reply names it and offers the latest day (owner, 2026-12-28).
    body = outcome.response
    assert body["kind"] == "clarification" and body["result"] is None
    assert body["clarification"] == {
        "question": "Your data ends on Nov 30, 2026, so there is no data for today (Dec 16, "
        "2026). What would you like to check?",
        "options": ["Nov 30, 2026 (latest day)"],
    }


# ----- two periods -----


def test_a_comparison_with_today_outside_the_data_is_refused_without_figures(
    world_factory: Any,
) -> None:
    args = {
        "metric": "sales_amount",
        "agg": "sum",
        "a_start": "2026-12-16",
        "a_end": "2026-12-16",
        "b_preset": "last_month",
    }
    w = world(world_factory, [routed("compare_periods", args)])
    outcome, _ = w.ask("Compare today with last month")
    body = outcome.response
    assert body["kind"] == "unsupported"
    assert body["unsupported"]["reason"] == (
        "There is no data for Dec 16, 2026. The data covers Oct 1, 2026 to Nov 30, 2026."
    )


def test_a_comparison_never_uses_the_anchor_day_for_today(world_factory: Any) -> None:
    anchored = {
        "metric": "sales_amount",
        "agg": "sum",
        "a_start": "2026-11-30",
        "a_end": "2026-11-30",
        "b_start": "2026-11-29",
        "b_end": "2026-11-29",
    }
    w = world(
        world_factory, [routed("compare_periods", anchored), routed("compare_periods", anchored)]
    )
    outcome, _ = w.ask("today vs yesterday")
    body = outcome.response
    assert body["kind"] == "unsupported" and "Dec 16, 2026" in body["unsupported"]["reason"]
    assert len(w.api.requests) == 2


# ----- the buttons, clicked -----


def focus_draft(headline: str, detail: str) -> Any:
    return said(json.dumps({"headline": headline, "details": [detail], "caveats": []}))


DAY_ANSWER = ("No, Nov 30, 2026 was not unusual.", "Compared with Nov 2–29, 2026.")
WEEK_ANSWER = (
    "Yes, in Nov 24–30, 2026, Nov 27, 2026 was unusually high.",
    "Compared with Oct 27–Nov 23, 2026.",
)
FRENCH_ANSWER = ("Non, rien d'inhabituel le 30 nov. 2026.", "Comparé à la période 2–29 nov. 2026.")


def ask_live_then_click(
    world_factory: Any,
    label: str,
    chosen: dict[str, Any],
    reply: tuple[str, str] = DAY_ANSWER,
    locale: str = "en-CA",
) -> Any:
    w = world(
        world_factory,
        [routed("outlier_check", TODAY), routed("outlier_check", chosen), focus_draft(*reply)],
    )
    set_locale(w, locale)
    first, _ = w.ask(LIVE)
    assert first.response["kind"] == "clarification"
    return w, w.ask(label)


@pytest.mark.parametrize(
    ("label", "chosen", "dates", "reply", "unusual"),
    [
        (
            "Nov 30, 2026 (latest day)",
            NOV_30,
            '"start":"2026-11-30","end":"2026-11-30"',
            DAY_ANSWER,
            False,
        ),
        (
            "Nov 24–30, 2026 (latest 7 days)",
            {**OUTLIER, "start": "2026-11-24", "end": "2026-11-30"},
            '"start":"2026-11-24","end":"2026-11-30"',
            WEEK_ANSWER,
            True,
        ),
    ],
)
def test_each_button_continues_the_original_question_for_its_dates(
    world_factory: Any,
    label: str,
    chosen: dict[str, Any],
    dates: str,
    reply: tuple[str, str],
    unusual: bool,
) -> None:
    w, (outcome, _) = ask_live_then_click(world_factory, label, chosen, reply)
    body = outcome.response
    assert body["kind"] == "answer" and body["result"]["tool_name"] == "outlier_check"
    assert body["explanation_source"] == "ai" and body["answer"]["headline"] == reply[0]
    assert body["result"]["data"]["focus"]["unusual"] is unusual
    context = routing_context(w, 1)
    assert f'"chosen_period":{{{dates},"replaces":"today"}}' in context
    assert f'"question">"{LIVE}"' in context.replace("<question>", '"question">').replace(
        "</question>", ""
    )
    assert "calendar_days" not in context
    explanation = w.api.requests[2]["messages"][0]["content"]
    assert '"replaces":"today"' in explanation and LIVE in explanation


def test_a_french_button_continues_too(world_factory: Any) -> None:
    w, (outcome, _) = ask_live_then_click(
        world_factory, "30 nov. 2026 (dernier jour)", NOV_30, FRENCH_ANSWER, "fr-CA"
    )
    body = outcome.response
    assert body["explanation_source"] == "ai" and body["answer"]["headline"] == FRENCH_ANSWER[0]


def test_the_explanation_never_calls_the_chosen_dates_today(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            routed("outlier_check", TODAY),
            routed("outlier_check", NOV_30),
            focus_draft("No, today was not unusual.", DAY_ANSWER[1]),
            focus_draft(*DAY_ANSWER),
        ],
    )
    w.ask(LIVE)
    outcome, _ = w.ask("Nov 30, 2026 (latest day)")
    body = outcome.response
    assert body["explanation_source"] == "ai"
    assert body["answer"]["headline"] == DAY_ANSWER[0]
    retry = w.api.requests[3]["messages"][0]["content"]
    assert '"reason":"replaced_word"' in retry and '"rejected":["today"]' in retry


def test_the_routing_must_use_the_chosen_dates(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            routed("outlier_check", TODAY),
            routed("outlier_check", NOVEMBER),
            routed("outlier_check", NOV_30),
            focus_draft(*DAY_ANSWER),
        ],
    )
    w.ask(LIVE)
    outcome, _ = w.ask("Nov 30, 2026 (latest day)")
    assert outcome.response["kind"] == "answer"
    retry = w.api.requests[2]["messages"][2]["content"][0]["content"]
    assert "chosen_period" in retry and "2026-11-30" in retry


def test_a_click_after_a_failed_first_attempt(world_factory: Any) -> None:
    busy = error_response(429, {"retry-after-ms": "120000", "retry-after": "120"})
    w = world(
        world_factory,
        [
            routed("outlier_check", TODAY),
            busy,
            routed("outlier_check", NOV_30),
            focus_draft(*DAY_ANSWER),
        ],
    )
    w.ask(LIVE)
    click = QuestionRequest(
        USER, False, w.conversation_id, uuid.uuid4(), "Nov 30, 2026 (latest day)"
    )
    failed = ask_as(w, click)
    assert failed.error is not None and failed.error.code == "llm_busy"
    again = ask_as(w, click)  # the same client_message_id, run again
    assert again.response["kind"] == "answer"
    assert '"chosen_period"' in routing_context(w, 2)


def test_a_click_in_a_reopened_conversation_and_a_replay(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            routed("outlier_check", TODAY),
            routed("outlier_check", NOV_30),
            focus_draft(*DAY_ANSWER),
        ],
    )
    w.ask(LIVE)
    # Reopened later: a new cache and a new day; the history comes from the database.
    w.deps = dataclasses.replace(w.deps, clock=lambda: DEC_16 + timedelta(days=3))
    w.deps = dataclasses.replace(
        w.deps, frames=type(w.deps.frames)(w.deps.settings.frame_cache_entries)
    )
    click = QuestionRequest(
        USER, False, w.conversation_id, uuid.uuid4(), "Nov 30, 2026 (latest day)"
    )
    first = ask_as(w, click)
    assert first.response["kind"] == "answer"
    calls = len(w.api.requests)
    replay = ask_as(w, click)
    assert replay == first.response and len(w.api.requests) == calls


def test_a_click_after_a_new_dataset_version(world_factory: Any) -> None:
    w = world(world_factory, [routed("outlier_check", TODAY), routed("outlier_check", NOV_30)])
    w.ask(LIVE)
    # A new version whose data ends Nov 15: Nov 30 is now outside it, so it is refused.
    replace_data(w, daily_csv(end=date(2026, 11, 15)))
    outcome, _ = w.ask("Nov 30, 2026 (latest day)")
    body = outcome.response
    assert body["kind"] == "unsupported"
    assert "Nov 30, 2026" in body["unsupported"]["reason"]
    assert '"chosen_period"' in routing_context(w, 1)


def replace_data(w: Any, csv: str) -> None:
    from app.ingestion.csv_reader import read_csv
    from app.ingestion.pipeline import to_parquet
    from app.profiling import profile_table

    profiled = profile_table(read_csv(csv.encode("utf-8"), w.deps.settings))
    for key in list(w.storage.objects):
        if key.endswith(".parquet"):
            w.storage.objects[key] = to_parquet(profiled)
    w.deps = dataclasses.replace(
        w.deps, frames=type(w.deps.frames)(w.deps.settings.frame_cache_entries)
    )


def test_typed_text_that_is_not_a_button_takes_the_normal_path(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            routed("outlier_check", TODAY),
            routed(
                "aggregate_metric", {"metric": "sales_amount", "agg": "sum", "preset": "last_month"}
            ),
            draft("Sales in November are shown."),
        ],
    )
    w.ask(LIVE)
    outcome, _ = w.ask("What about last month?")
    assert outcome.response["kind"] == "answer"
    assert "chosen_period" not in routing_context(w, 1)


# ----- "Was Nov 30 unusual?": the headline answers for the day asked -----


def test_the_live_wrong_headline_is_regenerated_then_templated(world_factory: Any) -> None:
    live = focus_draft(
        "Yes, one unusual day: Nov 27, 2026 had high sales.", "Nov 30, 2026 was not flagged."
    )
    w = world(world_factory, [routed("outlier_check", NOV_30), live, live])
    outcome, _ = w.ask("Was Nov 30 unusual?")
    body = outcome.response
    assert body["explanation_source"] == "template"
    assert body["answer"]["headline"] == "No, Nov 30, 2026 was not unusual."
    assert body["answer"]["details"][:2] == [
        "Nov 30, 2026: $120.00. Compared with Nov 2–29, 2026.",
        "Also unusual earlier: Nov 27, 2026.",
    ]
    retry = w.api.requests[2]["messages"][0]["content"]
    assert '"reason":"verdict"' in retry


def test_a_right_headline_is_kept(world_factory: Any) -> None:
    w = world(world_factory, [routed("outlier_check", NOV_30), focus_draft(*DAY_ANSWER)])
    outcome, _ = w.ask("Was Nov 30 unusual?")
    assert outcome.response["explanation_source"] == "ai"
    assert outcome.response["answer"]["headline"] == DAY_ANSWER[0]


def test_after_a_click_a_tool_without_a_period_runs_as_routed(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            routed("outlier_check", TODAY),
            routed("dataset_overview", {}),
            draft("The data has 61 rows."),
        ],
    )
    w.ask(LIVE)
    outcome, _ = w.ask("Nov 30, 2026 (latest day)")
    body = outcome.response
    assert body["kind"] == "answer" and body["result"]["tool_name"] == "dataset_overview"
    assert len(w.api.requests) == 3  # no retry


# ----- the live case on the demo data, end to end -----

DEMO = (Path(__file__).resolve().parents[2] / "sample-data" / "demo_retail_clean.csv").read_text(
    encoding="utf-8"
)
DEMO_OUTLIER = {"metric": "sales_amount", "agg": "sum", "grain": "day"}


def test_the_live_case_on_the_demo_data(world_factory: Any) -> None:
    bad = focus_draft(
        "Yes, one unusual day: Nov 27, 2026 had high sales.", "Nov 30 was not flagged."
    )
    w = world(
        world_factory,
        [
            routed("outlier_check", {**DEMO_OUTLIER, "preset": "last_month"}),
            routed("outlier_check", {**DEMO_OUTLIER, "preset": "last_month"}),
            routed("outlier_check", {**DEMO_OUTLIER, "start": "2026-11-30", "end": "2026-11-30"}),
            bad,
            bad,
        ],
        csv=DEMO,
    )
    first, _ = w.ask(LIVE)
    assert_buttons(first.response)
    outcome, _ = w.ask("Nov 30, 2026 (latest day)")
    body = outcome.response
    assert body["explanation_source"] == "template"
    assert body["answer"]["headline"] == "No, Nov 30, 2026 was not unusual."
    assert body["answer"]["details"][:2] == [
        "Nov 30, 2026: $4,110.06. Compared with Nov 2–29, 2026.",
        "Also unusual earlier: Nov 27, 2026.",
    ]
    assert "today" not in json.dumps(body["answer"]).casefold()
    assert "-$" not in json.dumps(body["answer"])  # no lower limit below zero
    assert round(body["result"]["data"]["bounds"]["upper"], 2) == 13291.91


# ----- security review step 7.4 (2026-12-28, B-L1) -----


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA"])
def test_a_model_clarification_imitating_the_literal_reply_is_not_a_button(
    world_factory: Any, locale: str
) -> None:
    text, labels = REPLY[locale]
    word = "today" if locale == "en-CA" else "aujourd'hui"
    imitation = {"question": text.format(word=word), "options": labels}
    w = world(
        world_factory,
        [routed("ask_clarification", imitation), routed("outlier_check", NOV_30)],
    )
    set_locale(w, locale)
    first, _ = w.ask("Which store sold the most?")
    body = first.response
    # Only the app writes the literal-day reply and its buttons: the app's rephrase text, with
    # no options to click.
    assert body["kind"] == "clarification" and body["clarification"]["options"] == []
    # Typing a label anyway is a new question, never a continuation of the imitation.
    w.ask(labels[0])
    assert "chosen_period" not in routing_context(w, 1)
