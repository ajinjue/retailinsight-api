"""A fake Anthropic API at the network edge, for the real SDK client.

Only the external service is faked: requests go through anthropic.Anthropic (its retries,
timeouts and error classes run for real) into an httpx2 MockTransport that answers with
responses built from the SDK's own types. Recorded responses (tests/cassettes/) replace these
once the owner has recorded real ones (step 5.3).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx2
from anthropic.types.beta import (
    BetaMessage,
    BetaTextBlock,
    BetaThinkingBlock,
    BetaToolUseBlock,
    BetaUsage,
)

from app.ai.client import ClaudeClient
from app.ai.deadline import Deadline
from app.config import Settings
from tests.conftest import make_settings

Answer = Callable[[httpx2.Request], httpx2.Response]


def usage(
    input_tokens: int = 1000,
    output_tokens: int = 200,
    cache_read: int = 0,
    cache_write: int = 0,
    iterations: list[dict[str, Any]] | None = None,
) -> BetaUsage:
    return BetaUsage.model_validate(
        {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": cache_write,
            "iterations": iterations,
        }
    )


def message(
    content: list[Any],
    *,
    stop_reason: str = "end_turn",
    model: str = "claude-opus-5-5",
    usage_: BetaUsage | None = None,
    stop_details: dict[str, Any] | None = None,
) -> BetaMessage:
    return BetaMessage.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [b.model_dump() if hasattr(b, "model_dump") else b for b in content],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "stop_details": stop_details,
            "usage": (usage_ or usage()).model_dump(),
        }
    )


def text(value: str) -> BetaTextBlock:
    return BetaTextBlock(type="text", text=value, citations=None)


def thinking() -> BetaThinkingBlock:
    return BetaThinkingBlock(type="thinking", thinking="", signature="sig")


def tool_use(name: str, arguments: dict[str, Any], block_id: str = "toolu_1") -> BetaToolUseBlock:
    return BetaToolUseBlock(type="tool_use", id=block_id, name=name, input=arguments)


def json_response(body: BetaMessage, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status,
        content=body.model_dump_json().encode("utf-8"),
        headers={"content-type": "application/json", "request-id": "req_fake"},
    )


def error_response(status: int, headers: dict[str, str] | None = None) -> httpx2.Response:
    body = {"type": "error", "error": {"type": "api_error", "message": "secret question text"}}
    return httpx2.Response(
        status,
        content=json.dumps(body).encode("utf-8"),
        headers={"content-type": "application/json", "retry-after-ms": "1", **(headers or {})},
    )


@dataclass
class FakeApi:
    """Answers each request with the next queued response (or a callable)."""

    responses: list[httpx2.Response | Answer | Exception] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    headers: list[dict[str, str]] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content.decode("utf-8")))
        self.headers.append(dict(request.headers))
        if not self.responses:
            raise AssertionError("unexpected extra call to the Anthropic API")
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer(request)
        return answer

    def client(self, settings: Settings | None = None, **overrides: Any) -> ClaudeClient:
        http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(self.handle))
        return ClaudeClient(settings or make_settings(**overrides), http_client=http)


class FakeTime:
    """A monotonic clock and sleep for Deadline: nothing really waits in tests."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def deadline(self, budget_s: float = 100.0) -> Deadline:
        return Deadline(budget_s, clock=self, sleep=self.sleep)

    def slow(self, seconds: float, answer: httpx2.Response | Exception) -> Answer:
        """An API answer that takes this long (the clock moves) before it arrives or fails."""

        def respond(_: httpx2.Request) -> httpx2.Response:
            self.now += seconds
            if isinstance(answer, Exception):
                raise answer
            return answer

        return respond
