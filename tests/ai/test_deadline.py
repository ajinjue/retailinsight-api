"""Per-question deadline (TD-041): the Claude client and the explanation step stay inside it."""

from __future__ import annotations

import httpx2
import pytest

from app.ai.client import MIN_ATTEMPT_S
from app.ai.deadline import Deadline
from app.ai.explain import MIN_EXPLAIN_S, explain_result
from app.errors import LlmBusyError, LlmUnavailableError
from tests.ai.fakes import FakeApi, FakeTime, error_response, json_response, message, text
from tests.ai.test_explain import QUESTION, draft, reply, result

USER = [{"role": "user", "content": "What were total sales last month?"}]


def ok() -> httpx2.Response:
    return json_response(message([text("ok")]))


def read_timeout(api: FakeApi, call: int) -> float:
    return float(api.headers[call]["x-stainless-read-timeout"])


def test_the_deadline_counts_down_and_never_sleeps_past_its_end() -> None:
    time = FakeTime()
    deadline = time.deadline(10)
    time.now += 4
    assert deadline.remaining() == 6 and not deadline.expired()
    deadline.sleep(30)
    assert time.sleeps == [6] and deadline.expired() and deadline.remaining() == 0
    with pytest.raises(ValueError, match="positive"):
        Deadline(0)


def test_each_attempt_gets_the_smaller_of_the_call_timeout_and_the_time_left() -> None:
    time = FakeTime()
    api = FakeApi([ok(), ok()])
    client = api.client(anthropic_timeout_s=60)
    deadline = time.deadline(100)
    client.create(system="S", messages=USER, deadline=deadline)
    time.now += 75  # 25 s left
    client.create(system="S", messages=USER, deadline=deadline)
    assert read_timeout(api, 0) == 60 and read_timeout(api, 1) == 25


def test_a_hung_call_uses_only_its_own_timeout_then_the_retry_gets_the_rest() -> None:
    time = FakeTime()
    api = FakeApi([time.slow(60, httpx2.ReadTimeout("hung")), ok()])
    reply_ = api.client(anthropic_timeout_s=60).create(
        system="S", messages=USER, deadline=time.deadline(100)
    )
    assert reply_.text() == "ok"
    assert read_timeout(api, 0) == 60 and read_timeout(api, 1) == pytest.approx(40, abs=0.5)


def test_a_slow_api_ends_at_the_deadline_with_llm_unavailable() -> None:
    time = FakeTime()
    slow = [time.slow(50, httpx2.ReadTimeout("slow")) for _ in range(3)]
    api = FakeApi(slow)
    with pytest.raises(LlmUnavailableError):
        api.client(anthropic_timeout_s=60).create(
            system="S", messages=USER, deadline=time.deadline(100)
        )
    assert len(api.requests) == 2  # the third attempt would start with no time left
    assert time.now - 1000.0 <= 101


def test_retries_are_the_clients_own_and_wait_as_retry_after_says() -> None:
    time = FakeTime()
    api = FakeApi([error_response(529, {"retry-after-ms": "2000"}), error_response(500), ok()])
    reply_ = api.client(anthropic_max_retries=2).create(
        system="S", messages=USER, deadline=time.deadline(100)
    )
    assert reply_.text() == "ok" and len(api.requests) == 3
    assert time.sleeps[0] == 2.0 and 0 < time.sleeps[1] <= 1.0
    assert all(h.get("x-stainless-retry-count") == "0" for h in api.headers)  # SDK: no retries


def test_a_retry_after_longer_than_the_time_left_is_llm_busy_at_once() -> None:
    time = FakeTime()
    api = FakeApi([error_response(429, {"retry-after-ms": "30000", "retry-after": "30"})])
    with pytest.raises(LlmBusyError) as caught:
        api.client().create(system="S", messages=USER, deadline=time.deadline(20))
    assert len(api.requests) == 1 and time.sleeps == []
    assert caught.value.retry_after == 30


def test_retries_stop_after_the_configured_number() -> None:
    time = FakeTime()
    api = FakeApi([error_response(500) for _ in range(2)])
    with pytest.raises(LlmUnavailableError):
        api.client(anthropic_max_retries=1).create(
            system="S", messages=USER, deadline=time.deadline(100)
        )
    assert len(api.requests) == 2


@pytest.mark.parametrize(
    ("status", "headers"),
    [(400, {}), (401, {}), (500, {"x-should-retry": "false"})],
)
def test_failures_not_worth_retrying_are_not_retried(status: int, headers: dict[str, str]) -> None:
    time = FakeTime()
    api = FakeApi([error_response(status, headers)])
    with pytest.raises(LlmUnavailableError):
        api.client().create(system="S", messages=USER, deadline=time.deadline(100))
    assert len(api.requests) == 1


def test_x_should_retry_true_retries_a_status_that_is_normally_final() -> None:
    time = FakeTime()
    api = FakeApi([error_response(400, {"x-should-retry": "true"}), ok()])
    assert (
        api.client().create(system="S", messages=USER, deadline=time.deadline(100)).text() == "ok"
    )


def test_no_call_starts_with_less_than_the_minimum_attempt_time_left() -> None:
    time = FakeTime()
    api = FakeApi([])
    with pytest.raises(LlmUnavailableError):
        api.client().create(system="S", messages=USER, deadline=time.deadline(MIN_ATTEMPT_S - 0.1))
    assert api.requests == []


def test_explanation_with_too_little_time_left_is_the_template_without_a_call() -> None:
    time = FakeTime()
    api = FakeApi([])
    explained = explain_result(
        api.client(), QUESTION, result(), deadline=time.deadline(MIN_EXPLAIN_S - 1)
    )
    assert explained.answer.explanation_source == "template"
    assert explained.failures == ["deadline"] and explained.calls == []


def test_the_regeneration_is_skipped_when_the_first_attempt_used_the_time() -> None:
    time = FakeTime()
    api = FakeApi([time.slow(95, reply(draft(headline="Sales doubled.")))])
    explained = explain_result(api.client(), QUESTION, result(), deadline=time.deadline(100))
    assert explained.answer.explanation_source == "template"
    assert explained.failures == ["grounding:quantity_word", "deadline"]
    assert len(explained.calls) == 1
