"""eval/world.py: the stand-ins never reach Supabase, the probe's spies exist, and API
failures are classified (transient errors versus fatal ones)."""

from __future__ import annotations

import anthropic
import httpx2
import pytest

import app.ai.explain as explain_module
import app.ai.orchestrator as orchestrator_module
from app.ai.client import ClaudeClient
from app.errors import LlmBusyError, LlmUnavailableError
from eval.world import FATAL, TRANSIENT, Probe, build_world, classify, claude_client, eval_settings

REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def test_the_spied_names_exist() -> None:
    """Probe wraps these; if one is renamed, the evaluation would silently stop measuring."""
    assert callable(explain_module._check_draft)
    assert callable(explain_module.loggable_words)
    assert orchestrator_module.explain_result is explain_module.explain_result
    assert callable(ClaudeClient.create)


def test_supabase_is_unroutable_in_the_evaluation_settings() -> None:
    settings = eval_settings(model="claude-haiku-5-5", effort="low")
    assert settings.supabase_url.endswith(".invalid")
    assert ".invalid" in settings.database_url.get_secret_value()
    assert settings.daily_questions_registered >= 1000
    assert (settings.anthropic_model, settings.llm_effort) == ("claude-haiku-5-5", "low")


def _status(cls: type[anthropic.APIStatusError], status: int) -> Exception:
    response = httpx2.Response(status, request=REQUEST)
    return cls("no", response=response, body=None)


def _from(cause: Exception | None) -> Exception:
    error: Exception = LlmUnavailableError()
    if cause is not None:
        try:
            raise error from cause
        except LlmUnavailableError as exc:
            return exc
    return error


@pytest.mark.parametrize(
    ("cause", "kind", "severity"),
    [
        (None, "deadline", TRANSIENT),
        (_status(anthropic.RateLimitError, 429), "rate_limit", TRANSIENT),
        (_status(anthropic.InternalServerError, 529), "server", TRANSIENT),
        (anthropic.APITimeoutError(REQUEST), "timeout", TRANSIENT),
        (anthropic.APIConnectionError(request=REQUEST), "network", TRANSIENT),
        (_status(anthropic.InternalServerError, 500), "server", TRANSIENT),
        (_status(anthropic.AuthenticationError, 401), "auth", FATAL),
        (_status(anthropic.PermissionDeniedError, 403), "auth", FATAL),
        (_status(anthropic.BadRequestError, 400), "invalid_request", FATAL),
        (_status(anthropic.APIStatusError, 402), "billing", FATAL),
        (_status(anthropic.NotFoundError, 404), "api_error", FATAL),
    ],
)
def test_api_failures_are_classified(cause: Exception | None, kind: str, severity: str) -> None:
    error = classify(_from(cause))
    assert (error.kind, error.severity) == (kind, severity)


def test_an_overload_is_transient() -> None:
    busy = LlmBusyError(retry_after=1)
    try:
        raise busy from _status(anthropic.OverloadedError, 529)
    except LlmBusyError as exc:
        assert classify(exc).kind == "overloaded"


def test_the_database_stand_in_is_used_and_the_real_pool_restored() -> None:
    import psycopg_pool

    import app.db.pool

    settings = eval_settings(model="m", effort="medium")
    csv = b"order_date,sales_amount\n2026-01-01,1.00\n2026-01-02,2.00\n"
    world = build_world("tiny", csv, settings)
    try:
        assert world.database._pool is world.db  # the first connection used the stand-in
        assert app.db.pool.ConnectionPool is psycopg_pool.ConnectionPool
    finally:
        world.close()


def test_the_probe_restores_every_patch_when_the_question_raises() -> None:
    settings = eval_settings(model="m", effort="medium")
    client = claude_client(settings, httpx2.MockTransport(lambda _r: httpx2.Response(500)))
    original_check = explain_module._check_draft
    original_explain = orchestrator_module.explain_result
    with pytest.raises(RuntimeError), Probe().watching(client):
        raise RuntimeError("boom")
    assert "create" not in vars(client)
    assert explain_module._check_draft is original_check
    assert orchestrator_module.explain_result is original_explain
