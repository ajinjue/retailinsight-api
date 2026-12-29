"""Settings parsing and derived values."""

from __future__ import annotations

import json
import logging
import uuid

import pytest
from pydantic import ValidationError

from app.observability import JsonFormatter
from tests.conftest import make_settings


def test_comma_separated_lists() -> None:
    admin = uuid.uuid4()
    settings = make_settings(
        cors_origins=" https://a.lovable.app , http://localhost:8080 ",
        admin_user_ids=f"{admin}",
    )
    assert settings.cors_origins == ["https://a.lovable.app", "http://localhost:8080"]
    assert settings.admin_user_ids == [admin]


def test_supabase_urls_derived() -> None:
    settings = make_settings(supabase_url="https://abc.supabase.co/")
    assert settings.jwt_issuer == "https://abc.supabase.co/auth/v1"
    assert settings.jwks_url == "https://abc.supabase.co/auth/v1/.well-known/jwks.json"


def test_supabase_url_must_be_https() -> None:
    with pytest.raises(ValidationError):
        make_settings(supabase_url="http://abc.supabase.co")


def test_defaults_match_appendix_b() -> None:
    s = make_settings()
    assert s.supabase_jwt_secret is None
    assert (s.storage_bucket, s.anthropic_model, s.llm_effort) == (
        "datasets",
        "claude-haiku-5-5",  # owner decision 2026-12-16 (PRD D46)
        "medium",
    )
    assert (s.llm_max_tokens, s.prompt_version) == (16000, "v13")
    assert (s.llm_explain_max_tokens, s.anthropic_max_retries) == (8000, 2)
    assert (s.max_csv_mb, s.max_xlsx_mb, s.max_rows, s.max_columns) == (10, 5, 50000, 100)
    assert (s.daily_questions_registered, s.daily_questions_guest, s.daily_uploads) == (30, 15, 10)
    assert (s.global_daily_questions, s.global_daily_guest_questions) == (150, 100)


def test_timeouts_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        make_settings(db_pool_timeout_s=0)


def test_secrets_are_not_printed() -> None:
    settings = make_settings(anthropic_api_key="sk-very-secret")
    assert "sk-very-secret" not in repr(settings)


def test_settings_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import Settings

    monkeypatch.setenv("CORS_ORIGINS", "https://x.lovable.app")
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "k")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:6543/postgres")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("JWKS_TIMEOUT_S", "2.5")
    monkeypatch.setenv("PORT", "8080")  # set by the container; ignored by settings
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.jwks_timeout_s == 2.5
    assert settings.cors_origins == ["https://x.lovable.app"]


def test_json_log_line() -> None:
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, "hello %s", ("x",), None)
    record.fields = {"status": 200}
    line = json.loads(JsonFormatter().format(record))
    assert line["message"] == "hello x"
    assert line["status"] == 200
    assert line["level"] == "INFO"


def test_blank_jwt_secret_means_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    # SUPABASE_JWT_SECRET= (as in .env.example) must not enable HS256 with an empty key.
    monkeypatch.setenv("SUPABASE_JWT_SECRET", "")
    assert make_settings().supabase_jwt_secret is None


def test_short_jwt_secret_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(supabase_jwt_secret="too-short")


def test_env_example_loads_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    from app.config import Settings

    example = Path(__file__).resolve().parent.parent / ".env.example"
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    settings = Settings(_env_file=example)  # type: ignore[call-arg]
    assert settings.supabase_jwt_secret is None
    assert settings.demo_dataset_id is None
    assert settings.admin_user_ids == []
    assert settings.jwks_timeout_s == 5


def test_question_times_default_inside_cloud_runs_120_seconds() -> None:
    s = make_settings()
    assert (s.question_deadline_s, s.question_wait_s, s.question_lease_s) == (100, 110, 130)
    assert s.max_concurrent_questions == 2 and s.sse_heartbeat_s == 10


def test_the_wait_must_outlast_the_deadline_and_stay_under_120_seconds() -> None:
    with pytest.raises(ValidationError, match="QUESTION_WAIT_S"):
        make_settings(question_deadline_s=110, question_wait_s=105)
    with pytest.raises(ValidationError):
        make_settings(question_wait_s=120)
