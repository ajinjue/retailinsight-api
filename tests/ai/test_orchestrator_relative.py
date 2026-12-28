"""Relative periods are the real calendar (owner decision 2026-12-28) through the question flow.

The fake API answers at the network edge and the clock is pinned. Each test names the data it
uses (daily rows, one per day) and today's date; the app's replies, buttons, clicks, notes and
follow-ups are checked as saved.
"""

from __future__ import annotations

import dataclasses
import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from app.ai.tool_schemas import encode_arguments
from app.ai.tools import wire_tools
from tests.ai.test_orchestrator import USER, draft, routed, said
from tests.ai.test_orchestrator import world_factory as world_factory  # noqa: F401 - fixture
from tests.ai.test_orchestrator_literal_days import replace_data

DEC_16 = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)  # a Wednesday
SALES = {"column": "sales_amount", "agg": "sum"}
AMOUNT = re.compile(r"\$|%|\d[.,]\d{2}(?!\d)")
THIS_VS_LAST = "Compare sales this month with last month"
LAST_VS_BEFORE = "Compare sales last month with the month before"


def daily_csv(start: date, end: date) -> str:
    lines = ["order_date,store,sales_amount"]
    day, i = start, 0
    while day <= end:
        lines.append(f"{day.isoformat()},{'North' if i % 2 else 'South'},{100 + i % 7}.00")
        day += timedelta(days=1)
        i += 1
    return "\n".join(lines) + "\n"


def world(
    factory: Any,
    responses: list[Any],
    *,
    start: date = date(2026, 10, 1),
    end: date = date(2026, 11, 30),
    now: datetime = DEC_16,
    locale: str = "en-CA",
    zone: str = "America/Toronto",
) -> Any:
    w = factory(responses, csv=daily_csv(start, end))
    w.deps = dataclasses.replace(w.deps, clock=lambda: now)
    w.db.state.business[USER] = (zone, locale, "CAD")
    return w


def compare(a: dict[str, Any], b: dict[str, Any], block: str = "toolu_1", **extra: Any) -> Any:
    args = {"metric": SALES, "period_a": a, "period_b": b, **extra}
    return routed("compare_periods", encode_arguments(wire_tools()["compare_periods"], args), block)


def dates(start: str, end: str) -> dict[str, str]:
    return {"start": start, "end": end}


MTD = {"preset": "month_to_date"}
LAST_MONTH = {"preset": "last_month"}


def context(w: Any, index: int = 0) -> str:
    return str(w.api.requests[index]["messages"][0]["content"])


def compared(body: dict[str, Any]) -> tuple[tuple[str, str], tuple[str, str]]:
    data = body["result"]["data"]
    return (
        (data["period_a"]["start"], data["period_a"]["end"]),
        (data["period_b"]["start"], data["period_b"]["end"]),
    )


def no_figure(body: dict[str, Any]) -> None:
    assert body["result"] is None and body["answer"] is None
    shown = body["clarification"] or body["unsupported"]
    assert not AMOUNT.search(json.dumps(shown, ensure_ascii=False))


# ----- this month against last month, by where the data ends -----


def test_data_ending_last_month_gets_the_reply_with_a_comparison_button(
    world_factory: Any,
) -> None:
    w = world(world_factory, [compare(MTD, dates("2026-11-01", "2026-11-16"))])
    outcome, _ = w.ask(THIS_VS_LAST)
    body = outcome.response
    assert body["kind"] == "clarification"
    assert body["clarification"] == {
        "question": "Your data ends on Nov 30, 2026, so there is no data for this month "
        "(Dec 1–16, 2026). What would you like to check?",
        "options": ["Compare November 2026 with October 2026"],
    }
    no_figure(body)
    assert len(w.api.requests) == 1  # no analysis, no explanation
    [run] = w.runs()
    assert (run["tool_name"], run["status"], run["result_json"]) == (
        "compare_periods",
        "clarification",
        None,
    )
    assert '"today":"2026-12-16"' in context(w)
    assert '"data_covers":"2026-10-01..2026-11-30"' in context(w)


def test_the_reply_in_french(world_factory: Any) -> None:
    w = world(world_factory, [compare(MTD, dates("2026-11-01", "2026-11-16"))], locale="fr-CA")
    outcome, _ = w.ask("Compare les ventes de ce mois-ci avec le mois dernier")
    assert outcome.response["clarification"] == {
        "question": "Vos données s'arrêtent au 30 nov. 2026 : il n'y a donc aucune donnée pour "
        "ce mois-ci (1–16 déc. 2026). Que voulez-vous vérifier?",
        "options": ["Comparer novembre 2026 avec octobre 2026"],
    }


def test_a_routed_last_month_is_made_the_same_days(world_factory: Any) -> None:
    # Data up to today: month_to_date against the whole of last month becomes the same days.
    w = world(
        world_factory,
        [compare(MTD, LAST_MONTH), said("not json"), said("not json")],
        end=date(2026, 12, 16),
    )
    outcome, _ = w.ask(THIS_VS_LAST)
    body = outcome.response
    assert body["kind"] == "answer"
    assert compared(body) == (("2026-12-01", "2026-12-16"), ("2026-11-01", "2026-11-16"))
    assert body["result"]["anchor_date"] == "2026-12-16"
    assert body["result"]["date_range"]["anchor"] == "today"
    assert not any("same days only" in c for c in body["answer"]["caveats"])


def test_data_ending_mid_month_compares_the_same_days_and_says_so(world_factory: Any) -> None:
    w = world(
        world_factory,
        [compare(MTD, dates("2026-11-01", "2026-11-16")), said("not json"), said("not json")],
        end=date(2026, 12, 10),
    )
    outcome, _ = w.ask(THIS_VS_LAST)
    body = outcome.response
    assert compared(body) == (("2026-12-01", "2026-12-10"), ("2026-11-01", "2026-11-10"))
    assert body["answer"]["caveats"][0] == (
        "Same days compared, Dec 1–10, 2026 and Nov 1–10, 2026: your data ends on Dec 10, 2026."
    )
    [run] = w.runs()
    assert run["parameters_json"]["period_a"] == {"start": "2026-12-01", "end": "2026-12-10"}
    assert run["parameters_json"]["period_b"] == {"start": "2026-11-01", "end": "2026-11-10"}


def test_last_month_with_data_ending_inside_it_compares_the_same_days(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare(LAST_MONTH, dates("2026-10-01", "2026-10-31")),
            said("not json"),
            said("not json"),
        ],
        end=date(2026, 11, 15),
    )
    outcome, _ = w.ask(LAST_VS_BEFORE)
    assert compared(outcome.response) == (
        ("2026-11-01", "2026-11-15"),
        ("2026-10-01", "2026-10-15"),
    )


def test_last_month_against_the_month_before_compares_whole_months(world_factory: Any) -> None:
    w = world(
        world_factory,
        [compare(LAST_MONTH, dates("2026-10-01", "2026-10-31")), said("x"), said("x")],
    )
    outcome, _ = w.ask(LAST_VS_BEFORE)
    assert compared(outcome.response) == (
        ("2026-11-01", "2026-11-30"),
        ("2026-10-01", "2026-10-31"),
    )
    assert not any("same days" in c for c in outcome.response["answer"]["caveats"])


def test_data_ending_a_year_ago_names_both_periods(world_factory: Any) -> None:
    w = world(
        world_factory,
        [compare(MTD, dates("2026-11-01", "2026-11-16"))],
        start=date(2025, 10, 1),
        end=date(2025, 11, 30),
    )
    outcome, _ = w.ask(THIS_VS_LAST)
    assert outcome.response["clarification"] == {
        "question": "Your data ends on Nov 30, 2025, so there is no data for this month "
        "(Dec 1–16, 2026) or the same days last month (Nov 1–16, 2026). What would you like "
        "to check?",
        "options": ["Compare November 2025 with October 2025"],
    }


# ----- a button only when every period in it has data -----


def test_one_month_of_data_offers_that_month(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(LAST_MONTH, dates("2026-10-01", "2026-10-31"), "toolu_2"),
        ],
        start=date(2026, 11, 1),
    )
    this, _ = w.ask(THIS_VS_LAST)
    assert this.response["clarification"]["options"] == ["November 2026 (latest month)"]
    last, _ = w.ask(LAST_VS_BEFORE)
    assert last.response["clarification"] == {
        "question": "Your data covers Nov 1, 2026 to Nov 30, 2026, so there is no data for the "
        "month before (Oct 1–31, 2026). What would you like to check?",
        "options": ["November 2026 (latest full month)"],
    }


def test_half_a_month_of_data(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(LAST_MONTH, dates("2026-10-01", "2026-10-31"), "toolu_2"),
        ],
        start=date(2026, 11, 1),
        end=date(2026, 11, 15),
    )
    this, _ = w.ask(THIS_VS_LAST)
    assert this.response["clarification"]["options"] == ["Nov 1–15, 2026 (latest month)"]
    last, _ = w.ask(LAST_VS_BEFORE)
    body = last.response
    # No full month and no earlier month: the reply has no button.
    assert body["kind"] == "unsupported"
    assert body["unsupported"] == {
        "reason": "Your data covers Nov 1, 2026 to Nov 15, 2026, so there is no data for the "
        "month before (Oct 1–31, 2026).",
        "missing_fields": [],
        "suggested_alternative": "Try a period within those dates.",
    }
    no_figure(body)


def test_a_single_period_without_data_offers_the_latest_such_period(world_factory: Any) -> None:
    args = {"metric": "sales_amount", "agg": "sum", "preset": "month_to_date"}
    w = world(world_factory, [routed("aggregate_metric", args)])
    outcome, _ = w.ask("What are sales this month?")
    assert outcome.response["clarification"] == {
        "question": "Your data ends on Nov 30, 2026, so there is no data for this month "
        "(Dec 1–16, 2026). What would you like to check?",
        "options": ["November 2026 (latest month)"],
    }


def test_last_year_wholly_before_the_data_says_where_it_starts(world_factory: Any) -> None:
    args = {"metric": "sales_amount", "agg": "sum", "start": "2025-01-01", "end": "2025-12-31"}
    w = world(world_factory, [routed("aggregate_metric", args)], start=date(2026, 3, 1))
    outcome, _ = w.ask("What were sales last year?")
    body = outcome.response
    assert body["kind"] == "unsupported"  # no full year in the data: no button
    assert body["unsupported"]["reason"] == (
        "Your data covers Mar 1, 2026 to Nov 30, 2026, so there is no data for last year "
        "(Jan 1–Dec 31, 2025)."
    )


# ----- data that starts partway through a period -----


def test_this_year_against_last_year_says_last_year_is_incomplete(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare({"preset": "year_to_date"}, dates("2025-01-01", "2025-11-30")),
            said("x"),
            said("x"),
        ],
        start=date(2025, 6, 1),
        now=datetime(2026, 11, 30, 18, 0, tzinfo=UTC),
    )
    outcome, _ = w.ask("Compare sales this year with last year")
    body = outcome.response
    # Not cut: about 11 months against 6, and the answer says which period is incomplete.
    assert compared(body) == (("2026-01-01", "2026-11-30"), ("2025-06-01", "2025-11-30"))
    assert body["answer"]["caveats"][0] == (
        "Jan 1–Nov 30, 2025 is incomplete: your data starts on Jun 1, 2025."
    )


def test_an_explicit_year_partly_before_the_data_says_so_in_french(world_factory: Any) -> None:
    args = {"metric": "sales_amount", "agg": "sum", "start": "2025-01-01", "end": "2025-12-31"}
    w = world(
        world_factory,
        [routed("aggregate_metric", args), said("x"), said("x")],
        start=date(2025, 6, 1),
        locale="fr-CA",
    )
    outcome, _ = w.ask("Quelles ont été les ventes en 2025?")
    assert outcome.response["answer"]["caveats"][0] == (
        "La période 2025 est incomplète : vos données commencent le 1 juin 2025."
    )


# ----- the button, clicked -----


def ask_then_click(w: Any, question: str = THIS_VS_LAST) -> Any:
    first, _ = w.ask(question)
    [label] = first.response["clarification"]["options"]
    return w.ask(label)


def test_a_click_continues_the_original_question_with_real_dates(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(dates("2026-11-01", "2026-11-30"), dates("2026-10-01", "2026-10-31"), "t2"),
            draft("Sales this month were higher than last month."),
            draft("Sales were higher in the first period."),
        ],
    )
    outcome, _ = ask_then_click(w)
    body = outcome.response
    assert body["kind"] == "answer" and body["explanation_source"] == "ai"
    assert compared(body) == (("2026-11-01", "2026-11-30"), ("2026-10-01", "2026-10-31"))
    routing = context(w, 1)
    assert THIS_VS_LAST in routing  # the original question, measure and all
    assert (
        '"chosen_period":{"a_start":"2026-11-01","a_end":"2026-11-30","b_start":"2026-10-01",'
        '"b_end":"2026-10-31","replaces":"this month / last month"}'
    ) in routing
    retry = w.api.requests[3]["messages"][0]["content"]
    assert '"reason":"replaced_word"' in retry and '"rejected":["this month"]' in retry
    assert body["answer"]["headline"] == "Sales were higher in the first period."


def test_a_french_click(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(dates("2026-11-01", "2026-11-30"), dates("2026-10-01", "2026-10-31"), "t2"),
            said("x"),
            said("x"),
        ],
        locale="fr-CA",
    )
    outcome, _ = ask_then_click(w, "Compare les ventes de ce mois-ci avec le mois dernier")
    assert compared(outcome.response) == (
        ("2026-11-01", "2026-11-30"),
        ("2026-10-01", "2026-10-31"),
    )


def test_the_click_must_use_the_buttons_dates(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(MTD, dates("2026-11-01", "2026-11-16"), "t2"),
            compare(dates("2026-11-01", "2026-11-30"), dates("2026-10-01", "2026-10-31"), "t3"),
            said("x"),
            said("x"),
        ],
    )
    outcome, _ = ask_then_click(w)
    assert outcome.response["kind"] == "answer"
    retry = w.api.requests[2]["messages"][2]["content"][0]["content"]
    assert "chosen_period" in retry and "2026-10-31" in retry


def test_a_click_after_another_version_was_made_current(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(dates("2026-11-01", "2026-11-30"), dates("2026-10-01", "2026-10-31"), "t2"),
        ],
    )
    w.ask(THIS_VS_LAST)
    # Version 1 is made current again: its data covers only Jun to Sep 2026.
    replace_data(w, daily_csv(date(2026, 6, 1), date(2026, 9, 30)))
    outcome, _ = w.ask("Compare November 2026 with October 2026")
    body = outcome.response
    assert body["kind"] == "unsupported"  # the clicked dates, refused plainly (TD-057)
    assert body["unsupported"]["reason"].startswith("There is no data for Nov 1–30, 2026")
    assert '"chosen_period"' in context(w, 1)


# ----- follow-ups -----


def test_a_follow_up_after_a_click_keeps_the_clicked_dates(world_factory: Any) -> None:
    clicked = (dates("2026-11-01", "2026-11-30"), dates("2026-10-01", "2026-10-31"))
    w = world(
        world_factory,
        [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(*clicked, "t2"),
            said("x"),
            said("x"),
            # "And by store?": the routing goes back to this month, is sent back once, then
            # keeps the clicked dates.
            compare(MTD, dates("2026-11-01", "2026-11-16"), "t3", dimension="store"),
            compare(*clicked, "t4", dimension="store"),
            said("x"),
            said("x"),
        ],
    )
    ask_then_click(w)
    outcome, _ = w.ask("And by store?")
    body = outcome.response
    assert body["kind"] == "answer"  # never the button again
    assert compared(body) == (("2026-11-01", "2026-11-30"), ("2026-10-01", "2026-10-31"))
    routing = context(w, 4)
    assert '"earlier_chosen_period":{"a_start":"2026-11-01"' in routing
    retry = w.api.requests[5]["messages"][2]["content"][0]["content"]
    assert "earlier_chosen_period" in retry


def test_a_follow_up_after_a_single_click_keeps_its_dates(world_factory: Any) -> None:
    mtd = {"metric": "sales_amount", "agg": "sum", "preset": "month_to_date"}
    november = {"metric": "sales_amount", "agg": "sum", "start": "2026-11-01", "end": "2026-11-30"}
    w = world(
        world_factory,
        [
            routed("aggregate_metric", mtd),
            routed("aggregate_metric", november, "t2"),
            said("x"),
            said("x"),
            routed("group_by_dimension", {**november, "dimension": "store"}, "t3"),
            said("x"),
            said("x"),
        ],
    )
    first, _ = w.ask("What are sales this month?")
    w.ask(first.response["clarification"]["options"][0])
    outcome, _ = w.ask("And by store?")
    assert outcome.response["kind"] == "answer"
    assert outcome.response["result"]["date_range"]["start"] == "2026-11-01"
    assert '"earlier_chosen_period":{"start":"2026-11-01","end":"2026-11-30"' in context(w, 4)


def test_a_follow_up_naming_a_new_relative_period_uses_the_real_calendar(
    world_factory: Any,
) -> None:
    clicked = (dates("2026-11-01", "2026-11-30"), dates("2026-10-01", "2026-10-31"))
    w = world(
        world_factory,
        [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(*clicked, "t2"),
            said("x"),
            said("x"),
            compare(dates("2026-10-01", "2026-12-16"), dates("2026-07-01", "2026-09-16"), "t3"),
        ],
    )
    ask_then_click(w)
    outcome, _ = w.ask("And this quarter against last quarter?")
    body = outcome.response
    # Q4 so far against Jul 1-Sep 16: the data starts Oct 1, so the earlier quarter has none;
    # the latest quarter alone has data, so it is the button.
    assert body["kind"] == "clarification"
    assert body["clarification"]["options"] == ["Oct 1–Nov 30, 2026 (latest quarter)"]
    assert "earlier_chosen_period" not in context(w, 4)


def test_a_french_follow_up_naming_a_new_period(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(dates("2026-11-01", "2026-11-30"), dates("2026-10-01", "2026-10-31"), "t2"),
            said("x"),
            said("x"),
            routed(
                "aggregate_metric",
                {"metric": "sales_amount", "agg": "sum", "preset": "last_month"},
                "t3",
            ),
            said("x"),
            said("x"),
        ],
        locale="fr-CA",
    )
    ask_then_click(w, "Compare les ventes de ce mois-ci avec le mois dernier")
    outcome, _ = w.ask("Et le mois dernier ?")
    body = outcome.response
    assert body["kind"] == "answer"
    assert body["result"]["date_range"]["start"] == "2026-11-01"
    assert "earlier_chosen_period" not in context(w, 4)


# ----- the clock -----


def test_the_business_time_zone_already_on_the_next_day(world_factory: Any) -> None:
    # 23:30 UTC on Dec 31 is 12:30 on Jan 1, 2027 in Auckland: this month is January.
    w = world(
        world_factory,
        [compare(dates("2027-01-01", "2027-01-01"), dates("2026-12-01", "2026-12-01"))],
        end=date(2026, 12, 31),
        now=datetime(2026, 12, 31, 23, 30, tzinfo=UTC),
        zone="Pacific/Auckland",
    )
    outcome, _ = w.ask(THIS_VS_LAST)
    assert '"today":"2027-01-01"' in context(w)
    assert outcome.response["clarification"]["options"] == [
        "Compare December 2026 with November 2026"
    ]


def test_today_against_yesterday_gets_a_button_now(world_factory: Any) -> None:
    w = world(
        world_factory,
        [compare(dates("2026-12-16", "2026-12-16"), dates("2026-12-15", "2026-12-15"))],
    )
    outcome, _ = w.ask("Compare sales today with yesterday")
    assert outcome.response["clarification"]["options"] == [
        "Compare Nov 30, 2026 with Nov 29, 2026"
    ]


def test_a_period_counted_from_the_end_of_the_data_goes_back_once(world_factory: Any) -> None:
    # Data ends Nov 20: "this month" counted from the data would be Nov 1-20.
    nov = {"metric": "sales_amount", "agg": "sum", "start": "2026-11-01", "end": "2026-11-20"}
    mtd = {"metric": "sales_amount", "agg": "sum", "preset": "month_to_date"}
    w = world(
        world_factory,
        [routed("aggregate_metric", nov), routed("aggregate_metric", mtd, "t2")],
        end=date(2026, 11, 20),
    )
    outcome, _ = w.ask("What are sales this month?")
    retry = w.api.requests[1]["messages"][2]["content"][0]["content"]
    assert "real calendar" in retry and "2026-12-16" in retry
    assert outcome.response["clarification"]["options"] == ["Nov 1–20, 2026 (latest month)"]


@pytest.mark.parametrize("question", ["What were sales overall?", "Total sales by store"])
def test_an_answer_without_a_period_is_measured_from_today(
    world_factory: Any, question: str
) -> None:
    args = {"metric": "sales_amount", "agg": "sum"}
    name = "aggregate_metric" if "overall" in question else "group_by_dimension"
    if name == "group_by_dimension":
        args["dimension"] = "store"
    w = world(world_factory, [routed(name, args), said("x"), said("x")])
    outcome, _ = w.ask(question)
    assert outcome.response["result"]["anchor_date"] == "2026-12-16"


def test_explicit_dates_are_unchanged(world_factory: Any) -> None:
    w = world(
        world_factory,
        [
            compare(dates("2026-11-01", "2026-11-30"), dates("2026-10-01", "2026-10-31")),
            said("x"),
            said("x"),
        ],
    )
    outcome, _ = w.ask("Compare November 2026 with October 2026")
    body = outcome.response
    assert compared(body) == (("2026-11-01", "2026-11-30"), ("2026-10-01", "2026-10-31"))
    assert "earlier_chosen_period" not in context(w)


# ----- security review (2026-12-28) -----


def test_a_model_clarification_imitating_the_apps_reply_is_not_a_button(
    world_factory: Any,
) -> None:
    imitation = {
        "question": "Your data ends on Nov 30, 2026, so there is no data for this month "
        "(Dec 1–16, 2026). What would you like to check?",
        "options": ["Compare November 2026 with October 2026", "Something else"],
    }
    w = world(world_factory, [routed("ask_clarification", imitation)])
    outcome, _ = w.ask(THIS_VS_LAST)
    body = outcome.response
    # L1: the app's rephrase text, with no options to click.
    assert body["kind"] == "clarification" and body["clarification"]["options"] == []


# ----- after a click: follow-ups keep the dates, new questions run on all the data -----
# (owner review of PR #72: these four questions all ended in the rephrase reply)

SUM_ARGS = {"metric": "sales_amount", "agg": "sum"}
NOV = {"start": "2026-11-01", "end": "2026-11-30"}
AFTER_CLICK = {
    # case: (tool, arguments, routed with no date range)
    "total": ("aggregate_metric", SUM_ARGS, True),
    "highest": (
        "top_bottom_n",
        {**SUM_ARGS, "dimension": "store", "n": 1, "direction": "top"},
        True,
    ),
    "weekly": ("time_series_summary", {**SUM_ARGS, "grain": "week"}, True),
    "most": (
        "top_bottom_n",
        {**SUM_ARGS, "dimension": "store", "n": 1, "direction": "top", **NOV},
        False,
    ),
}
ASKED = {
    "en-CA": {
        "total": "What are my total sales?",
        "highest": "Which store has the highest sales?",
        "weekly": "Show weekly sales over time",
        "most": "Which store sold the most?",
    },
    "fr-CA": {
        "total": "Quelles sont mes ventes totales?",
        "highest": "Quel magasin a les ventes les plus élevées?",
        "weekly": "Montre les ventes hebdomadaires",
        "most": "Quel magasin a le plus vendu?",
    },
}
ORIGINAL = {
    "en-CA": {"comparison": THIS_VS_LAST, "single": "What are sales this month?"},
    "fr-CA": {
        "comparison": "Compare les ventes de ce mois-ci avec le mois dernier",
        "single": "Quelles sont les ventes de ce mois-ci?",
    },
}


def clicked_world(factory: Any, kind: str, locale: str, then: list[Any]) -> Any:
    """The original question, its button clicked and answered, then the given replies."""
    if kind == "comparison":
        first = [
            compare(MTD, dates("2026-11-01", "2026-11-16")),
            compare(dates("2026-11-01", "2026-11-30"), dates("2026-10-01", "2026-10-31"), "c2"),
        ]
    else:
        first = [
            routed("aggregate_metric", {**SUM_ARGS, "preset": "month_to_date"}),
            routed("aggregate_metric", {**SUM_ARGS, **NOV}, "c2"),
        ]
    w = world(factory, [*first, said("x"), said("x"), *then], locale=locale)
    reply, _ = w.ask(ORIGINAL[locale][kind])
    [label] = reply.response["clarification"]["options"]
    clicked, _ = w.ask(label)
    assert clicked.response["kind"] == "answer"
    return w


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA"])
@pytest.mark.parametrize("kind", ["comparison", "single"])
@pytest.mark.parametrize("case", list(AFTER_CLICK))
def test_a_question_after_a_click_never_ends_in_the_rephrase(
    world_factory: Any, locale: str, kind: str, case: str
) -> None:
    name, args, no_range = AFTER_CLICK[case]
    # No date range twice (the one retry asks, then it is accepted), or November at once.
    then = [routed(name, args, "q1"), routed(name, args, "q2")] if no_range else []
    then = then or [routed(name, args, "q1")]
    w = clicked_world(world_factory, kind, locale, [*then, said("x"), said("x")])
    calls = len(w.api.requests)
    outcome, _ = w.ask(ASKED[locale][case])
    body = outcome.response
    assert body["kind"] == "answer", body
    routed_range = body["result"]["date_range"]
    assert routed_range["anchor"] == "today"
    if no_range:
        # A new question: all the data, after the one retry.
        assert (routed_range["start"], routed_range["end"]) == ("2026-10-01", "2026-11-30")
        retry = w.api.requests[calls + 1]["messages"][2]["content"][0]["content"]
        assert "earlier_chosen_period" in retry and "no date range" in retry
        assert len(w.api.requests) == calls + 4  # two routing calls, the explanation and its retry
    else:
        # One clicked period for a tool with one date range: accepted at once.
        assert (routed_range["start"], routed_range["end"]) == ("2026-11-01", "2026-11-30")
        assert len(w.api.requests) == calls + 3
    assert '"earlier_chosen_period"' in context(w, calls)


def test_a_follow_up_going_back_to_this_month_is_still_refused(world_factory: Any) -> None:
    back = compare(MTD, dates("2026-11-01", "2026-11-16"), "q1", dimension="store")
    again = compare(MTD, dates("2026-11-01", "2026-11-16"), "q2", dimension="store")
    w = clicked_world(world_factory, "comparison", "en-CA", [back, again])
    outcome, _ = w.ask("And by store?")
    body = outcome.response
    # Never the button again, and never a figure for this month.
    assert body["kind"] == "clarification" and body["clarification"]["options"] == []
    assert body["result"] is None
