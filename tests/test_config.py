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
    assert (s.llm_max_tokens, s.prompt_version) == (16000, "v14")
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
    # APP_ENV is unset here (production), so both addresses name one project (TD-117).
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://postgres.x:p@aws-0-x.pooler.supabase.com:6543/postgres"
    )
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


# ----- TD-117: in production both Supabase addresses name one project -----

PROD_REF = "prodprojectrefabcdef"
OTHER_REF = "otherprojectrefghijk"


def _pooler(ref: str, password: str | None = None) -> str:
    host = "aws-0-us-east-1.pooler.supabase.com"
    return f"postgresql://postgres.{ref}:{password or 'pw'}@{host}:6543/postgres"


def _production(**overrides: object) -> object:
    values: dict[str, object] = {
        "app_env": "production",
        "supabase_url": f"https://{PROD_REF}.supabase.co",
        "database_url": _pooler(PROD_REF),
    }
    values.update(overrides)
    return make_settings(**values)


@pytest.mark.parametrize(
    "database_url",
    [_pooler(PROD_REF), f"postgresql://postgres:pw@db.{PROD_REF}.supabase.co:5432/postgres"],
)
def test_production_accepts_one_project_through_the_pooler_or_the_direct_address(
    database_url: str,
) -> None:
    _production(database_url=database_url)


@pytest.mark.parametrize(
    "database_url",
    [_pooler(OTHER_REF), f"postgresql://postgres:pw@db.{OTHER_REF}.supabase.co:5432/postgres"],
)
def test_production_refuses_two_projects_and_names_both(database_url: str) -> None:
    with pytest.raises(ValidationError) as caught:
        _production(database_url=database_url)
    text = str(caught.value)
    assert f"names Supabase project {OTHER_REF} but SUPABASE_URL names {PROD_REF}" in text


@pytest.mark.parametrize(
    "database_url",
    [
        "postgresql://postgres:pw@localhost:5432/postgres",
        "postgresql://test:test@127.0.0.1:1/test",
        "postgresql://u:pw@db.example.com:5432/postgres",
        f"postgresql://postgres.{PROD_REF}:pw@pooler.example.com:6543/postgres",
        "postgresql://[broken",
    ],
)
def test_production_refuses_a_database_address_it_cannot_recognise(database_url: str) -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL must be the Supabase pooler"):
        _production(database_url=database_url)


@pytest.mark.parametrize(
    "supabase_url", ["http://localhost:54321", "https://example.com", "https://a.b.supabase.co"]
)
def test_production_refuses_a_supabase_url_it_cannot_recognise(supabase_url: str) -> None:
    with pytest.raises(ValidationError, match="SUPABASE_URL must be a Supabase project address"):
        _production(supabase_url=supabase_url)


@pytest.mark.parametrize("app_env", ["development", "test", "smoke"])
def test_other_environments_skip_the_project_check(app_env: str) -> None:
    _production(app_env=app_env, database_url=_pooler(OTHER_REF))
    _production(app_env=app_env, database_url="postgresql://test:test@127.0.0.1:1/test")


def _no_secret_in(error: ValidationError, secrets: list[str]) -> None:
    shown = str(error) + repr(error)
    for secret in secrets:
        assert secret not in shown


def _markers() -> dict[str, str]:
    # Built at run time (tests/CLAUDE.md): unique strings that must never appear in an error.
    tag = uuid.uuid4().hex
    return {
        "password": f"pw-{tag}-db",
        "secret_key": f"sk-{tag}-supabase",
        "anthropic_key": f"ak-{tag}-anthropic",
        "jwt_secret": f"jw-{tag[:16]}",  # under 32 bytes: refused as too short
    }


@pytest.mark.parametrize(
    "database_url_for",
    [
        lambda pw: _pooler(OTHER_REF, pw),  # two projects
        lambda pw: f"postgresql://postgres:{pw}@localhost:5432/postgres",  # not recognised
        lambda pw: f"postgresql://[broken:{pw}",  # unreadable
    ],
)
def test_the_project_check_never_shows_a_secret(database_url_for: object) -> None:
    m = _markers()
    database_url = database_url_for(m["password"])  # type: ignore[operator]
    with pytest.raises(ValidationError) as caught:
        _production(
            database_url=database_url,
            supabase_secret_key=m["secret_key"],
            anthropic_api_key=m["anthropic_key"],
        )
    _no_secret_in(caught.value, [m["password"], database_url, m["secret_key"], m["anthropic_key"]])


def test_other_settings_errors_never_show_a_secret_either() -> None:
    # hide_input_in_errors: before it, a failed check printed the raw settings it was given.
    m = _markers()
    database_url = _pooler(PROD_REF, m["password"])
    secrets = [m["password"], database_url, m["secret_key"], m["anthropic_key"], m["jwt_secret"]]
    common = {
        "database_url": database_url,
        "supabase_secret_key": m["secret_key"],
        "anthropic_api_key": m["anthropic_key"],
    }
    with pytest.raises(ValidationError) as times:
        make_settings(question_deadline_s=110, question_wait_s=105, **common)
    _no_secret_in(times.value, secrets)
    with pytest.raises(ValidationError) as short:
        make_settings(supabase_jwt_secret=m["jwt_secret"], **common)
    _no_secret_in(short.value, secrets)


def test_a_ref_without_the_real_shape_is_never_printed() -> None:
    # A password typed against the ref (no ":" between them) must not reach the message.
    marker = f"pw{uuid.uuid4().hex}"
    with pytest.raises(ValidationError) as caught:
        _production(database_url=_pooler(PROD_REF + marker))
    text = str(caught.value)
    assert f"names a different project but SUPABASE_URL names {PROD_REF}" in text
    assert marker not in text
