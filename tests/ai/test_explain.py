"""The explanation step: checked AI answer, one regeneration, then the template."""

from __future__ import annotations

import json
import logging
from functools import cache
from typing import Any

import pytest

from app.ai.explain import explain_result
from app.presentation.format import present
from app.schemas.analysis import PresentedResult
from tests.ai.fakes import FakeApi, error_response, json_response, message, text, thinking
from tests.analytics.helpers import call, demo

QUESTION = "How did sales change last month compared with October 2025?"


@cache
def result() -> PresentedResult:
    tool = call(
        "compare_periods",
        demo(),
        metric={"column": "sales_amount", "agg": "sum"},
        period_a={"preset": "last_month"},
        period_b={"start": "2025-10-01", "end": "2025-10-31"},
    )
    return present(tool, "en-CA", "CAD")


def draft(**overrides: Any) -> str:
    values = result().display.values
    body: dict[str, Any] = {
        "headline": f"Sales rose {values['pct_change']} to {values['period_a.value']}.",
        "details": [
            f"October 2025 brought {values['period_b.value']}; the change is {values['change']}."
        ],
        "caveats": [],
    }
    body.update(overrides)
    return json.dumps(body)


def reply(body: str, stop: str = "end_turn") -> Any:
    return json_response(message([thinking(), text(body)], stop_reason=stop))


def test_a_grounded_answer_is_returned_after_one_call() -> None:
    api = FakeApi([reply(draft())])
    explained = explain_result(api.client(), QUESTION, result())
    assert explained.answer.explanation_source == "ai"
    assert explained.failures == [] and len(explained.calls) == 1
    sent = api.requests[0]
    assert sent["output_config"]["format"]["schema"]["required"] == [
        "headline",
        "details",
        "caveats",
    ]
    assert sent["max_tokens"] == 8000
    assert "<result>" in sent["messages"][0]["content"]


def test_ai_text_is_sanitised_before_it_is_checked_and_returned() -> None:
    api = FakeApi([reply(draft(caveats=["See <b>the</b> [report](https://evil.example).\u200b"]))])
    answer = explain_result(api.client(), QUESTION, result()).answer
    assert answer.caveats == ["See the report ."]
    assert answer.explanation_source == "ai"


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (draft(headline="Sales rose 30% to about $190K."), "grounding:"),
        (draft(headline="word " * 30), "limits"),
        (draft(details=[]), "limits"),
        (draft(caveats=["a", "b", "c", "d"]), "too_many_items"),
        ("not json at all", "not_json"),
        (json.dumps({"headline": "x"}), "not_json"),
    ],
)
def test_a_failed_draft_is_regenerated_once(bad: str, reason: str) -> None:
    api = FakeApi([reply(bad), reply(draft())])
    explained = explain_result(api.client(), QUESTION, result())
    assert explained.answer.explanation_source == "ai"
    assert len(explained.calls) == 2
    assert explained.failures[0].startswith(reason)


def test_two_failures_give_the_template_and_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    bad = draft(headline="Sales doubled.")
    api = FakeApi([reply(bad), reply(bad)])
    with caplog.at_level(logging.WARNING):
        explained = explain_result(api.client(), QUESTION, result())
    assert explained.answer.explanation_source == "template"
    assert explained.failures == ["grounding:quantity_word", "grounding:quantity_word"]
    assert "templated answer used" in caplog.text
    assert "doubled" not in caplog.text and QUESTION not in caplog.text


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
def test_a_cut_off_or_refused_reply_counts_as_a_failure(stop: str) -> None:
    api = FakeApi([reply(draft(), stop=stop), reply(draft())])
    explained = explain_result(api.client(), QUESTION, result())
    assert explained.answer.explanation_source == "ai"
    assert explained.failures == ["incomplete" if stop == "max_tokens" else "refusal"]


def test_claude_unavailable_gives_the_template_without_more_calls() -> None:
    api = FakeApi([error_response(503) for _ in range(3)])
    explained = explain_result(api.client(), QUESTION, result())
    assert explained.answer.explanation_source == "template"
    assert explained.failures == ["llm_unavailable"]
    assert len(api.requests) == 3  # the SDK's own retries only, no regeneration


def test_a_huge_field_is_refused_before_sanitising() -> None:
    api = FakeApi([reply(draft(headline="[" * 5000)), reply(draft())])
    explained = explain_result(api.client(), QUESTION, result())
    assert explained.failures == ["limits"]
    assert explained.answer.explanation_source == "ai"
