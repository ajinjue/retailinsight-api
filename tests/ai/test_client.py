"""The Claude client: request shape, stop reasons, error mapping, usage and cost."""

from __future__ import annotations

import logging
from decimal import Decimal

import httpx2
import pytest

from app.ai.client import (
    DEFAULT_RETRY_AFTER_S,
    FALLBACK_BETA,
    TokenCount,
    estimate_cost,
    uses_fallback,
)
from app.ai.tools import tool_definitions
from app.errors import LlmBusyError, LlmUnavailableError
from tests.ai.fakes import (
    FakeApi,
    error_response,
    json_response,
    message,
    text,
    thinking,
    tool_use,
    usage,
)
from tests.conftest import make_settings

USER = [{"role": "user", "content": "What were total sales last month?"}]


def test_a_routing_call_sends_cached_system_tools_auto_choice_and_fallback() -> None:
    api = FakeApi(
        [
            json_response(
                message([thinking(), tool_use("dataset_overview", {})], stop_reason="tool_use")
            )
        ]
    )
    # Opus: the server-side refusal fallback applies to Opus and Sonnet only.
    reply = api.client(anthropic_model="claude-opus-5-5").create(
        system="SYSTEM", messages=USER, tools=tool_definitions()
    )
    sent = api.requests[0]
    assert sent["model"] == "claude-opus-5-5"
    assert sent["max_tokens"] == 16000
    assert sent["system"] == [
        {"type": "text", "text": "SYSTEM", "cache_control": {"type": "ephemeral"}}
    ]
    assert sent["tool_choice"] == {"type": "auto"}
    assert sent["tools"] == tool_definitions()  # strict as STRICT_LEVEL says (none at D)
    assert sent["output_config"] == {"effort": "medium"}
    assert sent["fallbacks"] == "default"
    assert FALLBACK_BETA in api.headers[0]["anthropic-beta"]
    assert "thinking" not in sent and "temperature" not in sent  # thinking is always on
    assert api.headers[0]["authorization"] == "Bearer test-not-a-key"  # SDK 2.x
    assert reply.kind == "ok"
    assert [c.name for c in reply.tool_calls()] == ["dataset_overview"]


def test_an_explanation_call_sends_the_output_schema_and_no_tools() -> None:
    api = FakeApi([json_response(message([text('{"headline": "x"}')]))])
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    reply = api.client().create(system="S", messages=USER, output_schema=schema, max_tokens=8000)
    sent = api.requests[0]
    assert sent["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": schema},
    }
    assert "tools" not in sent and "tool_choice" not in sent
    assert sent["max_tokens"] == 8000
    assert reply.text() == '{"headline": "x"}'


@pytest.mark.parametrize(
    ("model", "fallback"),
    [
        ("claude-opus-5-5", True),
        ("claude-sonnet-5-5", True),
        ("claude-haiku-5-5", False),
        ("claude-haiku-4-5", False),
    ],
)
def test_fallback_is_requested_for_opus_and_sonnet_only(model: str, fallback: bool) -> None:
    assert uses_fallback(model) is fallback
    api = FakeApi([json_response(message([text("ok")], model=model))])
    api.client(anthropic_model=model, llm_effort="low").create(system="S", messages=USER)
    assert ("fallbacks" in api.requests[0]) is fallback
    assert (FALLBACK_BETA in api.headers[0].get("anthropic-beta", "")) is fallback
    assert api.requests[0]["output_config"] == {"effort": "low"}


def test_a_refusal_is_a_decline_and_its_content_is_never_read() -> None:
    refused = message(
        [tool_use("aggregate_metric", {"partial": True})],
        stop_reason="refusal",
        stop_details={"type": "refusal", "category": "cyber", "explanation": None},
    )
    reply = FakeApi([json_response(refused)]).client().create(system="S", messages=USER)
    assert reply.kind == "refusal" and reply.refusal_category == "cyber"
    assert reply.tool_calls() == [] and reply.text() == ""


@pytest.mark.parametrize(
    "stop",
    [
        "max_tokens",
        "model_context_window_exceeded",
        "pause_turn",
        # anthropic 2.24/2.25: output that broke the schema must be discarded, tool calls too
        "schema_enforcement_failed",
        "server_timeout",
    ],
)
def test_a_cut_off_reply_is_incomplete_and_its_tool_input_is_never_used(stop: str) -> None:
    cut = message([tool_use("aggregate_metric", {"metric": {}})], stop_reason=stop)
    reply = FakeApi([json_response(cut)]).client().create(system="S", messages=USER)
    assert reply.kind == "incomplete" and reply.stop_reason == stop
    assert reply.tool_calls() == []


def test_429_after_the_sdk_retries_is_llm_busy_with_retry_after() -> None:
    api = FakeApi([error_response(429, {"retry-after": "12"}) for _ in range(3)])
    with pytest.raises(LlmBusyError) as caught:
        api.client().create(system="S", messages=USER)
    assert len(api.requests) == 3  # max_retries 2: one call and two retries
    assert caught.value.retry_after == 12
    assert caught.value.status_code == 503 and caught.value.code == "llm_busy"


def test_529_overloaded_is_llm_busy_and_a_missing_retry_after_gets_a_default() -> None:
    api = FakeApi([error_response(529) for _ in range(3)])
    with pytest.raises(LlmBusyError) as caught:
        api.client().create(system="S", messages=USER)
    assert caught.value.retry_after == DEFAULT_RETRY_AFTER_S  # no retry-after header


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_5xx_after_retries_is_llm_unavailable(status: int) -> None:
    api = FakeApi([error_response(status) for _ in range(3)])
    with pytest.raises(LlmUnavailableError):
        api.client().create(system="S", messages=USER)
    assert len(api.requests) == 3


def test_a_retry_that_succeeds_returns_the_answer() -> None:
    api = FakeApi([error_response(500), json_response(message([text("ok")]))])
    assert api.client().create(system="S", messages=USER).text() == "ok"


def test_a_timeout_is_llm_unavailable() -> None:
    api = FakeApi([httpx2.ReadTimeout("slow") for _ in range(3)])
    with pytest.raises(LlmUnavailableError):
        api.client().create(system="S", messages=USER)


def test_a_connection_failure_is_llm_unavailable() -> None:
    api = FakeApi([httpx2.ConnectError("down") for _ in range(3)])
    with pytest.raises(LlmUnavailableError):
        api.client(anthropic_max_retries=2).create(system="S", messages=USER)


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404])
def test_other_api_errors_are_logged_and_llm_unavailable_without_retrying(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    api = FakeApi([error_response(status)])
    with caplog.at_level(logging.WARNING), pytest.raises(LlmUnavailableError):
        api.client().create(system="S", messages=USER)
    assert len(api.requests) == 1
    record = next(r for r in caplog.records if r.name == "app.ai.client")
    assert record.levelno == logging.ERROR
    assert "secret question text" not in caplog.text  # API messages can quote the request


def test_usage_and_cost_include_cache_reads_and_writes() -> None:
    body = message([text("ok")], usage_=usage(2000, 500, cache_read=10_000, cache_write=4_000))
    client = FakeApi([json_response(body)]).client(anthropic_model="claude-opus-5-5")
    reply = client.create(system="S", messages=USER)
    u = reply.usage
    assert (u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens) == (
        2000,
        500,
        10_000,
        4_000,
    )
    # Opus 5.5: $4 in, $20 out, $0.20 cache read, $5 cache write (5 minutes), per million.
    expected = (Decimal(2000) * 4 + 500 * 20 + Decimal("10000") * Decimal("0.2") + 4000 * 5) / 10**6
    assert u.est_cost_usd == expected.quantize(Decimal("0.000001"))
    assert u.model_requested == u.model_served == "claude-opus-5-5"
    assert u.effort == "medium" and not u.fallback_used and u.llm_ms >= 0


def test_a_fallback_chain_is_priced_per_attempt_and_reported() -> None:
    iterations = [
        {
            "type": "message",
            "model": "claude-opus-5-5",
            "input_tokens": 1000,
            "output_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
        {
            "type": "fallback_message",
            "model": "claude-opus-4-8",
            "input_tokens": 1000,
            "output_tokens": 300,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
    ]
    body = message(
        [text("ok")], model="claude-opus-4-8", usage_=usage(1000, 300, iterations=iterations)
    )
    reply = FakeApi([json_response(body)]).client().create(system="S", messages=USER)
    assert reply.usage.fallback_used and reply.usage.model_served == "claude-opus-4-8"
    assert reply.usage.input_tokens == 2000
    expected = (Decimal(1000) * 4 + Decimal(1000) * 5 + 300 * 25) / 10**6
    assert reply.usage.est_cost_usd == expected.quantize(Decimal("0.000001"))


def test_haiku_5_5_prompts_over_100k_tokens_use_the_higher_prices() -> None:
    small = TokenCount("claude-haiku-5-5", input_tokens=100_000, output_tokens=1000)
    large = TokenCount("claude-haiku-5-5", input_tokens=90_000, cache_read_tokens=20_000)
    assert estimate_cost([small]) == Decimal("0.010500")  # 0.10 x 0.1 + 0.50 x 0.001
    assert estimate_cost([large]) == Decimal("0.046000")  # 0.50 x 0.09 + 0.05 x 0.02


def test_an_unknown_model_has_no_cost_and_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert estimate_cost([TokenCount("claude-future-9", input_tokens=10)]) is None
    assert "no price for model" in caplog.text


def test_creating_the_client_contacts_nothing() -> None:
    api = FakeApi()
    api.client()
    assert api.requests == []


def test_the_key_comes_from_settings_and_is_not_in_the_repr() -> None:
    settings = make_settings(anthropic_api_key="sk-test-value")
    assert "sk-test-value" not in repr(settings)
    api = FakeApi([json_response(message([text("ok")]))])
    api.client(settings).create(system="S", messages=USER)
    assert api.headers[0]["authorization"] == "Bearer sk-test-value"
