"""The only place that calls Claude (official SDK, beta Messages API).

Every setting comes from Settings: key, model, effort, max_tokens, timeout and retries. The
SDK client is created without contacting anything (startup never calls external services).

- Server-side refusal fallback ("default" routing, beta server-side-fallback-2026-07-01) is
  requested for Opus and Sonnet models only; Haiku models have none (PRD 10.9).
- stop_reason is checked before content is read: a refusal is a "refusal" reply (shown as a
  polite decline); max_tokens, a full context window or a paused turn is "incomplete", and
  its partial tool input is never used.
- Failures after the SDK's own retries become the Appendix C codes: 429 and 529 (overloaded)
  are llm_busy with retry_after; timeouts, connection errors and other 5xx are
  llm_unavailable; any other API error (a bad key, no credit, a schema the API refused) is
  logged as an ERROR and answered llm_unavailable. Exception messages are never logged or
  returned (they can quote the request).
- Usage and est_cost_usd (FR-29) cover cache reads and writes and every attempt of a fallback
  chain at the price of the model that ran it.
"""

from __future__ import annotations

import logging
import math
import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from time import perf_counter
from typing import Any, Literal

import anthropic
from anthropic.types.beta import (
    BetaMessage,
    BetaMessageParam,
    BetaOutputConfigParam,
    BetaTextBlockParam,
    BetaToolParam,
    BetaToolUseBlock,
)

from app.ai.deadline import Deadline
from app.config import MODEL_PRICES, ModelPrice, Settings
from app.errors import AppError, LlmBusyError, LlmUnavailableError

logger = logging.getLogger(__name__)

API_BASE_URL = "https://api.anthropic.com"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
_FALLBACK_FAMILIES = ("claude-opus-", "claude-sonnet-")
_OK_STOPS = frozenset({"end_turn", "tool_use"})
DEFAULT_RETRY_AFTER_S = 30
MAX_RETRY_AFTER_S = 300
_MILLION = Decimal(1_000_000)
_COST_STEP = Decimal("0.000001")  # analysis_runs.est_cost_usd is numeric(10,6)
# Deadline-bound calls (TD-041): an attempt with less time than this is not started, and the
# client's own backoff (no Retry-After) is BASE_BACKOFF_S * 2^attempt with jitter, capped.
MIN_ATTEMPT_S = 5.0
BASE_BACKOFF_S = 0.5
MAX_BACKOFF_S = 8.0
_RETRY_STATUSES = frozenset({408, 409, 429})

ReplyKind = Literal["ok", "refusal", "incomplete"]


def uses_fallback(model: str) -> bool:
    return model.startswith(_FALLBACK_FAMILIES)


@dataclass(frozen=True)
class TokenCount:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0

    @property
    def prompt_tokens(self) -> int:
        return (
            self.input_tokens
            + self.cache_read_tokens
            + self.cache_write_5m_tokens
            + self.cache_write_1h_tokens
        )


@dataclass(frozen=True)
class LlmUsage:
    """Telemetry of one call (FR-29); totals over every attempt of a fallback chain."""

    model_requested: str
    model_served: str
    effort: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    est_cost_usd: Decimal | None
    llm_ms: int
    fallback_used: bool


@dataclass(frozen=True)
class LlmReply:
    kind: ReplyKind
    message: BetaMessage
    usage: LlmUsage
    stop_reason: str | None
    refusal_category: str | None = None

    def tool_calls(self) -> list[BetaToolUseBlock]:
        """The tool calls of a complete reply (never of a refused or incomplete one)."""
        if self.kind != "ok":
            return []
        return [b for b in self.message.content if isinstance(b, BetaToolUseBlock)]

    def text(self) -> str:
        """The visible text of a complete reply (thinking and fallback blocks excluded)."""
        if self.kind != "ok":
            return ""
        return "".join(getattr(b, "text", "") for b in self.message.content if b.type == "text")


def _cost(price: ModelPrice, count: TokenCount) -> Decimal:
    long = price.long_prices
    if long is not None and price.long_above is not None and count.prompt_tokens > price.long_above:
        price = long
    total = (
        price.input * count.input_tokens
        + price.output * count.output_tokens
        + price.cache_read * count.cache_read_tokens
        + price.cache_write_5m * count.cache_write_5m_tokens
        + price.cache_write_1h * count.cache_write_1h_tokens
    )
    return total / _MILLION


def estimate_cost(counts: Iterable[TokenCount]) -> Decimal | None:
    """US dollars for these token counts at list prices; None if any model has no price."""
    total = Decimal(0)
    for count in counts:
        price = MODEL_PRICES.get(count.model)
        if price is None:
            logger.warning("no price for model %s; est_cost_usd left empty", count.model[:64])
            return None
        total += _cost(price, count)
    return total.quantize(_COST_STEP)


def _writes(usage: Any) -> tuple[int, int]:
    """Cache writes split into 5-minute and 1-hour (all 5-minute when not broken down)."""
    total = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    detail = getattr(usage, "cache_creation", None)
    one_hour = int(getattr(detail, "ephemeral_1h_input_tokens", 0) or 0) if detail else 0
    return total - one_hour, one_hour


def token_counts(message: BetaMessage, requested: str) -> list[TokenCount]:
    """One count per sampling attempt (each fallback hop at its own model), else the total."""
    usage = message.usage
    attempts = [i for i in (usage.iterations or []) if i.type in ("message", "fallback_message")]
    sources: Sequence[tuple[str, Any]] = (
        [(getattr(i, "model", None) or requested, i) for i in attempts]
        if attempts
        else [(message.model, usage)]
    )
    counts = []
    for model, source in sources:
        write_5m, write_1h = _writes(source)
        counts.append(
            TokenCount(
                model=str(model),
                input_tokens=int(source.input_tokens or 0),
                output_tokens=int(source.output_tokens or 0),
                cache_read_tokens=int(getattr(source, "cache_read_input_tokens", 0) or 0),
                cache_write_5m_tokens=write_5m,
                cache_write_1h_tokens=write_1h,
            )
        )
    return counts


def _retry_after(exc: anthropic.APIStatusError) -> int:
    header = exc.response.headers.get("retry-after")
    try:
        seconds = float(header) if header is not None else float(DEFAULT_RETRY_AFTER_S)
    except ValueError:
        seconds = float(DEFAULT_RETRY_AFTER_S)
    if not math.isfinite(seconds):
        seconds = float(DEFAULT_RETRY_AFTER_S)
    return min(max(math.ceil(seconds), 1), MAX_RETRY_AFTER_S)


def _fields(exc: anthropic.APIError) -> dict[str, Any]:
    status = getattr(exc, "status_code", None)
    return {
        "error_type": type(exc).__name__,
        "status": status,
        "api_request_id": getattr(exc, "request_id", None),
    }


def _retry_wait(exc: anthropic.APIError, attempt: int) -> float | None:
    """Seconds to wait before retrying, or None when the failure is not worth retrying."""
    if isinstance(exc, anthropic.APIStatusError):
        headers = exc.response.headers
        should = headers.get("x-should-retry")
        status = exc.status_code
        if should == "false" or (
            should != "true" and status not in _RETRY_STATUSES and status < 500
        ):
            return None
        for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
            value = headers.get(name)
            seconds: float
            try:
                seconds = float(value) * scale if value is not None else math.nan
            except ValueError:
                seconds = math.nan
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
    elif not isinstance(exc, anthropic.APIConnectionError):  # timeouts are connection errors
        return None
    jitter = 1 - 0.25 * random.random()  # noqa: S311 - backoff jitter, not security
    return min(BASE_BACKOFF_S * 2.0**attempt, MAX_BACKOFF_S) * jitter


def _possibly_billed(exc: anthropic.APIError) -> bool:
    """A failure with no HTTP reply (a timeout or a dropped connection; APITimeoutError is an
    APIConnectionError) may have been billed: the request may have reached Anthropic. An
    HTTP error reply (429, 529, 5xx, 4xx) was not billed (TD-066). A connection that never
    opened is counted as possibly billed too: telling it apart needs the SDK's transport
    exceptions (httpx2, not a declared dependency)."""
    return isinstance(exc, anthropic.APIConnectionError)


def _failed(exc: anthropic.APIError, *, possibly_billed: bool) -> AppError:
    error = _translate(exc)
    error.possibly_billed = possibly_billed or _possibly_billed(exc)
    return error


def _translate(exc: anthropic.APIError) -> AppError:
    """The Appendix C error for an SDK failure (after the SDK's retries)."""
    if isinstance(exc, anthropic.RateLimitError | anthropic.OverloadedError):
        logger.warning("Claude API busy", extra={"fields": _fields(exc)})
        return LlmBusyError(retry_after=_retry_after(exc))
    if isinstance(exc, anthropic.APIConnectionError | anthropic.InternalServerError):
        # APITimeoutError is an APIConnectionError; every 5xx is an InternalServerError.
        logger.warning("Claude API unavailable", extra={"fields": _fields(exc)})
        return LlmUnavailableError()
    logger.error("Claude API refused the request", extra={"fields": _fields(exc)})
    return LlmUnavailableError()


class ClaudeClient:
    """A thin wrapper of the SDK client with the project's settings and error mapping."""

    def __init__(self, settings: Settings, *, http_client: Any | None = None) -> None:
        self.model = settings.anthropic_model
        self.effort = settings.llm_effort
        self.max_tokens = settings.llm_max_tokens
        self.explain_max_tokens = settings.llm_explain_max_tokens
        self.timeout_s = settings.anthropic_timeout_s
        self.max_retries = settings.anthropic_max_retries
        self._sdk = anthropic.Anthropic(
            api_key=settings.anthropic_api_key.get_secret_value(),
            base_url=API_BASE_URL,
            timeout=settings.anthropic_timeout_s,
            max_retries=settings.anthropic_max_retries,
            http_client=http_client,
        )

    def create(
        self,
        *,
        system: str,
        messages: Sequence[BetaMessageParam],
        tools: Sequence[BetaToolParam] = (),
        output_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        deadline: Deadline | None = None,
    ) -> LlmReply:
        """One Messages call. The system prompt (and the tools before it) is cached.

        Without a deadline the SDK's own timeout and retries apply (settings). With one (per
        question, TD-041) the client retries by itself instead of the SDK, so every attempt
        and every wait fits inside it (see _create_within).
        """
        system_blocks: list[BetaTextBlockParam] = [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
        ]
        output_config: BetaOutputConfigParam = {"effort": self.effort}
        if output_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": output_schema}
        fallback = uses_fallback(self.model)
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens or self.max_tokens,
            "system": system_blocks,
            "messages": list(messages),
            "output_config": output_config,
            "tools": list(tools) if tools else anthropic.omit,
            "tool_choice": {"type": "auto"} if tools else anthropic.omit,
            "betas": [FALLBACK_BETA] if fallback else anthropic.omit,
            "fallbacks": "default" if fallback else anthropic.omit,
        }
        if deadline is not None:
            return self._create_within(request, deadline)
        started = perf_counter()
        try:
            message = self._sdk.beta.messages.create(**request)
        except anthropic.APIError as exc:
            raise _failed(exc, possibly_billed=False) from exc
        return self._reply(message, int((perf_counter() - started) * 1000))

    def _create_within(self, request: dict[str, Any], deadline: Deadline) -> LlmReply:
        """The call with this client's own retries, bounded by the deadline.

        The SDK's backoff follows Retry-After for up to 60 s, so SDK retries cannot be kept
        inside a deadline; here the SDK runs with max_retries=0. Each attempt gets
        min(anthropic_timeout_s, time left), so one hung call cannot use the whole deadline.
        A retry (429, 529, 5xx, 408, 409, connection failure or timeout; x-should-retry
        wins) is made only when its wait plus MIN_ATTEMPT_S still fits; otherwise the last
        failure is returned at once (llm_busy with retry_after, or llm_unavailable).
        """
        started = perf_counter()
        sdk = self._sdk.with_options(max_retries=0)
        attempt = 0
        sent = False  # an earlier attempt may have been billed without a reply
        while True:
            left = deadline.remaining()
            if left < MIN_ATTEMPT_S:
                logger.warning("no time left for a Claude call", extra={"fields": {"left_s": left}})
                error = LlmUnavailableError()
                error.possibly_billed = sent
                raise error
            try:
                message = sdk.with_options(timeout=min(self.timeout_s, left)).beta.messages.create(
                    **request
                )
            except anthropic.APIError as exc:
                wait = _retry_wait(exc, attempt)
                if (
                    attempt >= self.max_retries
                    or wait is None
                    or wait + MIN_ATTEMPT_S > deadline.remaining()
                ):
                    raise _failed(exc, possibly_billed=sent) from exc
                sent = sent or _possibly_billed(exc)
                logger.warning(
                    "retrying a Claude call", extra={"fields": {**_fields(exc), "wait_s": wait}}
                )
                deadline.sleep(wait)
                attempt += 1
                continue
            return self._reply(message, int((perf_counter() - started) * 1000))

    def _reply(self, message: BetaMessage, llm_ms: int) -> LlmReply:
        counts = token_counts(message, self.model)
        fallback_used = any(i.type == "fallback_message" for i in message.usage.iterations or [])
        usage = LlmUsage(
            model_requested=self.model,
            model_served=str(message.model),
            effort=self.effort,
            input_tokens=sum(c.input_tokens for c in counts),
            output_tokens=sum(c.output_tokens for c in counts),
            cache_read_tokens=sum(c.cache_read_tokens for c in counts),
            cache_write_tokens=sum(
                c.cache_write_5m_tokens + c.cache_write_1h_tokens for c in counts
            ),
            est_cost_usd=estimate_cost(counts),
            llm_ms=llm_ms,
            fallback_used=fallback_used,
        )
        stop = message.stop_reason
        if stop == "refusal":
            category = getattr(message.stop_details, "category", None)
            logger.warning(
                "Claude declined the request",
                extra={"fields": {"category": category, "model": usage.model_served}},
            )
            return LlmReply("refusal", message, usage, stop, category)
        if stop not in _OK_STOPS:
            logger.warning("Claude reply incomplete", extra={"fields": {"stop_reason": stop}})
            return LlmReply("incomplete", message, usage, stop)
        return LlmReply("ok", message, usage, stop)
