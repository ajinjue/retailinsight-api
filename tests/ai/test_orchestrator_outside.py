"""A question about a period wholly outside the data gets the app's own reply (TD-057).

The fake API routes to a data tool with a period after (or before) the data; the app answers
with the existing "unsupported" kind, naming the period and the dates the data covers, in the
business locale, with no explanation call and no number. The data covers 2026-09-03 to
2026-11-28 (tests/ai/test_orchestrator.py CSV).
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from app.schemas.conversations import QuestionResponse
from tests.ai.test_orchestrator import (
    SUM,
    USER,
    good_draft,
    routed,
    the_question,
)
from tests.ai.test_orchestrator import world_factory as world_factory  # noqa: F401 - fixture
from tests.questions.helpers import message_rows

DECEMBER_2027 = {**SUM, "start": "2027-12-01", "end": "2027-12-31"}
REPLIES = {
    "en-CA": (
        "There is no data for Dec 1–31, 2027. The data covers Sep 3, 2026 to Nov 28, 2026.",
        "Try a period within those dates.",
    ),
    "fr-CA": (
        "Il n'y a aucune donnée pour la période 1–31 déc. 2027. Les données couvrent du "
        "3 sept. 2026 au 28 nov. 2026.",
        "Essayez une période comprise dans ces dates.",
    ),
}
AMOUNT = re.compile(r"\$|%|\d[.,]\d{2}(?!\d)")  # a currency mark, a percentage or decimals


def set_locale(w: Any, locale: str) -> None:
    w.db.state.business[USER] = ("America/Toronto", locale, "CAD")


@pytest.mark.parametrize("locale", ["en-CA", "fr-CA"])
def test_a_period_after_the_data_gets_the_apps_reply_without_a_number(
    world_factory: Any, locale: str
) -> None:
    w = world_factory([routed("aggregate_metric", DECEMBER_2027)])
    set_locale(w, locale)
    outcome, req = w.ask("What were sales in December 2027?")
    assert outcome.error is None and outcome.response is not None
    body = outcome.response
    reason, alternative = REPLIES[locale]
    assert body["kind"] == "unsupported"
    assert body["unsupported"] == {
        "reason": reason,
        "missing_fields": [],
        "suggested_alternative": alternative,
    }
    assert body["answer"] is None and body["result"] is None
    assert body["explanation_source"] is None
    assert not AMOUNT.search(reason + alternative)
    assert len(w.api.requests) == 1  # routing only: no retry, no explanation call
    assert w.stages == ["understanding", "choosing", "validating", "calculating"]
    [run] = w.runs()
    assert (run["tool_name"], run["status"]) == ("aggregate_metric", "unsupported")
    assert run["parameters_json"]["date_range"] == {"start": "2027-12-01", "end": "2027-12-31"}
    assert run["result_json"] is None and run["chart_spec_json"] is None
    assert run["validation_retries"] == 0 and run["explanation_source"] is None
    assert the_question(w, req)["status"] == "complete"
    [saved] = message_rows(w.db, role="assistant")
    assert saved["content"] == f"{reason}\n{alternative}"


def test_a_period_before_the_data_is_refused_too(world_factory: Any) -> None:
    w = world_factory(
        [routed("aggregate_metric", {**SUM, "start": "2025-01-01", "end": "2025-01-31"})]
    )
    outcome, _ = w.ask("Sales in January 2025?")
    assert outcome.response is not None
    assert outcome.response["unsupported"]["reason"] == (
        "There is no data for Jan 1–31, 2025. The data covers Sep 3, 2026 to Nov 28, 2026."
    )


@pytest.mark.parametrize(
    ("periods", "named"),
    [
        (
            {
                "a_start": "2026-11-01",
                "a_end": "2026-11-30",
                "b_start": "2025-11-01",
                "b_end": "2025-11-30",
            },
            "Nov 1–30, 2025",
        ),
        (
            {
                "a_start": "2027-11-01",
                "a_end": "2027-11-30",
                "b_start": "2025-11-01",
                "b_end": "2025-11-30",
            },
            "Nov 1–30, 2027 and Nov 1–30, 2025",
        ),
    ],
)
def test_a_comparison_names_the_period_or_periods_outside_the_data(
    world_factory: Any, periods: dict[str, str], named: str
) -> None:
    # Less than a year of data, with explicit months (relative periods get the app's reply
    # with a button instead: tests/ai/test_orchestrator_relative.py).
    w = world_factory([routed("compare_periods", {**SUM, **periods})])
    outcome, _ = w.ask("Compare sales in November 2026 with November 2025")
    assert outcome.response is not None
    reason = outcome.response["unsupported"]["reason"]
    assert reason == f"There is no data for {named}. The data covers Sep 3, 2026 to Nov 28, 2026."
    assert outcome.response["result"] is None  # never a change from 0


def test_the_saved_reply_opens_as_a_question_response_and_repeats_without_a_call(
    world_factory: Any,
) -> None:
    w = world_factory([routed("aggregate_metric", DECEMBER_2027)])
    outcome, req = w.ask("What were sales in December 2027?")
    assert outcome.response is not None
    [saved] = message_rows(w.db, role="assistant")
    QuestionResponse.model_validate(saved["answer_json"])  # the frontend's contract
    assert w.deps.store.lookup(req) == outcome.response  # same client_message_id: saved answer
    assert len(w.api.requests) == 1


def test_a_follow_up_after_the_reply_works(world_factory: Any) -> None:
    w = world_factory(
        [routed("aggregate_metric", DECEMBER_2027), routed("aggregate_metric", SUM), good_draft()]
    )
    w.ask("What were sales in December 2027?")
    outcome, _ = w.ask("And over all the data?")
    assert outcome.response is not None and outcome.response["kind"] == "answer"
    context = w.api.requests[1]["messages"][0]["content"]
    assert "There is no data for Dec 1–31, 2027." in context  # the earlier turn, as history


def test_a_period_partly_outside_is_still_answered(world_factory: Any) -> None:
    partly = {**SUM, "start": "2026-11-01", "end": "2026-12-31"}
    w = world_factory([routed("aggregate_metric", partly), good_draft()])
    outcome, _ = w.ask("Sales from November to December 2026?")
    assert outcome.response is not None and outcome.response["kind"] == "answer"
    assert outcome.response["result"]["tool_name"] == "aggregate_metric"
