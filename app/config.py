"""Application settings: every environment variable, read once through pydantic-settings.

Variable names follow Build Guide Appendix B (docs/build-guide-appendices.md); the *_TIMEOUT_S
settings are additions so every external call has an explicit, configurable timeout.
Secrets are SecretStr and never logged.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from types import MappingProxyType
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.supabase_project import PROJECT_REF, ref_from_database_url, ref_from_supabase_url

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})

# How long the JWK Set stays cached, and the minimum gap between refetches triggered by a
# token whose key id is not in the cached set (stops random kid values from making every
# request call Supabase).
JWKS_CACHE_SECONDS = 600
JWKS_UNKNOWN_KID_COOLDOWN_SECONDS = 60
# While refreshing keeps failing, the last good set is still used for up to this long after its
# cache lifetime ends (a Supabase blip must not sign everyone out).
JWKS_STALE_GRACE_SECONDS = 3600

# Shutdown budget (TD-032/TD-069). Cloud Run sends SIGTERM and kills the process
# CLOUD_RUN_SHUTDOWN_S later; uvicorn runs with --timeout-graceful-shutdown GRACEFUL_SHUTDOWN_S
# (start command, step 8.1). The settings' shutdown times plus the graceful time must stay within
# SHUTDOWN_BUDGET_S, which leaves 1 s for the process to exit.
CLOUD_RUN_SHUTDOWN_S = 10
GRACEFUL_SHUTDOWN_S = 4
SHUTDOWN_BUDGET_S = 9


@dataclass(frozen=True)
class ModelPrice:
    """US dollars per million tokens (platform.claude.com/docs/en/about-claude/pricing)."""

    input: Decimal
    cache_write_5m: Decimal
    cache_write_1h: Decimal
    cache_read: Decimal
    output: Decimal
    # Prompts over this many tokens (input + cache reads + cache writes) use long_prices.
    long_above: int | None = None
    long_prices: ModelPrice | None = None


def _price(
    prices: str, *, long_above: int | None = None, long_prices: ModelPrice | None = None
) -> ModelPrice:
    """From "input write_5m write_1h read output" (US dollars per million tokens)."""
    i, w5, w1, r, o = (Decimal(part) for part in prices.split())
    return ModelPrice(i, w5, w1, r, o, long_above=long_above, long_prices=long_prices)


# List prices checked on 2026-12-11. Used only for est_cost_usd (FR-29); the Anthropic Console
# spend limit is the real ceiling (PRD 14). A model not listed gets no cost estimate and a
# WARNING. Server-side fallback can serve a turn on another model, so each model that can
# answer a fallback is listed too.
MODEL_PRICES = MappingProxyType(
    {
        "claude-opus-5-5": _price("4 5 8 0.20 20"),
        "claude-opus-5": _price("5 6.25 10 0.50 25"),
        "claude-opus-4-8": _price("5 6.25 10 0.50 25"),
        "claude-sonnet-5-5": _price("2 2.50 4 0.10 10"),
        "claude-sonnet-5": _price("2 2.50 4 0.20 10"),
        "claude-haiku-5-5": _price(
            "0.10 0.125 0.20 0.01 0.50",
            long_above=100_000,
            long_prices=_price("0.50 0.625 1 0.05 2.50"),
        ),
        "claude-haiku-4-5": _price("1 1.25 2 0.10 5"),
    }
)


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


def _check_origin(origin: str) -> str:
    if origin == "*" or "*" in origin:
        raise ValueError("CORS_ORIGINS must list exact origins; wildcards are not allowed")
    parts = urlsplit(origin)
    exact = f"{parts.scheme}://{parts.netloc}"
    if parts.scheme not in ("http", "https") or not parts.netloc or origin != exact:
        raise ValueError(
            f"CORS origin {origin!r} must be scheme://host[:port] with no path or trailing slash"
        )
    if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
        raise ValueError(f"CORS origin {origin!r} must use https (http only for localhost)")
    return origin


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        env_ignore_empty=True,  # VAR= means "unset", not an empty value
        # A failed check must never print the settings it was given: without this, pydantic
        # puts the raw input (DATABASE_URL and the keys included) into the error text that a
        # start-up traceback shows (TD-117 branch, 2027-01-01).
        hide_input_in_errors=True,
    )

    # Production unless set (security review step 7.4, B-L2): a deploy that loses APP_ENV
    # never serves /docs or logs at DEBUG. Local development sets APP_ENV=development.
    app_env: Literal["development", "production", "test", "smoke"] = "production"
    cors_origins: Annotated[list[str], NoDecode]

    supabase_url: str
    supabase_secret_key: SecretStr
    supabase_jwt_secret: SecretStr | None = None
    database_url: SecretStr
    storage_bucket: str = "datasets"

    anthropic_api_key: SecretStr
    # Owner decision 2026-12-16 (PRD D46): Haiku at medium effort; set ANTHROPIC_MODEL to
    # claude-opus-5-5 to use Opus (server-side refusal fallback applies to Opus only).
    anthropic_model: str = "claude-haiku-5-5"
    llm_effort: Literal["low", "medium", "high"] = "medium"
    llm_max_tokens: int = Field(default=16000, gt=0)
    # The explanation call writes at most ~200 words; the rest of its budget is thinking.
    llm_explain_max_tokens: int = Field(default=8000, gt=0)
    anthropic_max_retries: int = Field(default=2, ge=0, le=5)
    prompt_version: str = "v14"

    max_csv_mb: int = Field(default=10, gt=0)
    max_xlsx_mb: int = Field(default=5, gt=0)
    max_rows: int = Field(default=50000, gt=0)
    max_columns: int = Field(default=100, gt=0)
    # Rows x columns: bounds the memory of one upload (Render free tier: 512 MB).
    max_cells: int = Field(default=2_000_000, gt=0)

    daily_questions_registered: int = Field(default=30, ge=0)
    daily_questions_guest: int = Field(default=15, ge=0)
    daily_uploads: int = Field(default=10, ge=0)
    global_daily_questions: int = Field(default=150, ge=0)
    # Guests together, inside the global cap (security review step 7.4, B-M2): scripted guest
    # accounts cannot use up the day for registered users. Counted in ops.daily_question_totals
    # (migration 012, TD-105), which the guest purge never lowers.
    global_daily_guest_questions: int = Field(default=100, ge=0)
    # Per-user request limits on /api (TD-019, step 7.4 B-M3; app/ratelimit.py), per instance.
    # The website's busiest page makes about 5 /api requests: three page loads in a row fit.
    rate_limit_burst: int = Field(default=40, gt=0)
    rate_limit_per_minute: int = Field(default=60, gt=0)
    rate_limit_guest_burst: int = Field(default=30, gt=0)
    rate_limit_guest_per_minute: int = Field(default=30, gt=0)
    # Routes that create rows (analyze, conversations, feedback, insights), on top of the above.
    write_limit_burst: int = Field(default=10, gt=0)
    write_limit_per_minute: int = Field(default=10, gt=0)
    write_limit_guest_burst: int = Field(default=5, gt=0)
    write_limit_guest_per_minute: int = Field(default=5, gt=0)
    # Rows each user may create per UTC day, counted from the database (all instances).
    daily_runs_registered: int = Field(default=300, ge=0)
    daily_runs_guest: int = Field(default=60, ge=0)
    daily_conversations_registered: int = Field(default=100, ge=0)
    daily_conversations_guest: int = Field(default=30, ge=0)

    demo_dataset_id: UUID | None = None
    admin_user_ids: Annotated[list[UUID], NoDecode] = []

    # Timeouts in seconds for every external call.
    jwks_timeout_s: float = Field(default=5.0, gt=0)
    db_connect_timeout_s: float = Field(default=5.0, gt=0)
    db_pool_timeout_s: float = Field(default=5.0, gt=0)
    db_statement_timeout_s: float = Field(default=15.0, gt=0)
    # /health/db: its own connection, so a short limit (TD-018).
    db_health_timeout_s: float = Field(default=2.0, gt=0)
    http_timeout_s: float = Field(default=10.0, gt=0)
    anthropic_timeout_s: float = Field(default=60.0, gt=0)

    # Questions (step 5.1b). Cloud Run stops a request at 120 s (PRD 14): each question gets
    # QUESTION_DEADLINE_S from its claim for every Claude call (TD-041); an endpoint waits at
    # most QUESTION_WAIT_S, then answers question_in_progress while the work goes on. A
    # pending question older than deadline + margin (the lease) may be run again.
    question_deadline_s: float = Field(default=100.0, gt=0)
    question_wait_s: float = Field(default=110.0, gt=0, lt=120)
    question_lease_margin_s: float = Field(default=30.0, gt=0)
    max_concurrent_questions: int = Field(default=2, ge=1, le=16)
    sse_heartbeat_s: float = Field(default=10.0, gt=0)
    # Shutdown (best effort; the lease is the guarantee): wait this long for running
    # questions, then mark the rest failed (pool wait, then statement limit), then close the
    # pool. With --timeout-graceful-shutdown 4 the planned total fits Cloud Run's 10 s (build
    # log 2026-12-12; checked by _check_shutdown_budget).
    shutdown_wait_s: float = Field(default=2.0, ge=0, le=5, allow_inf_nan=False)
    # At least 0.01 s: 0 would fall back to the 5 s pool or 15 s statement settings, and a
    # statement limit under 1 ms becomes statement_timeout '0', which means no limit.
    shutdown_db_wait_s: float = Field(default=1.0, ge=0.01, le=3, allow_inf_nan=False)
    shutdown_statement_s: float = Field(default=1.0, ge=0.01, le=3, allow_inf_nan=False)
    pool_close_s: float = Field(default=1.0, ge=0.01, le=3, allow_inf_nan=False)

    # Host limits (TD-032/TD-069): tune per host (Render 512 MB, Cloud Run) without code.
    # Parsed versions kept in memory; a worst-case frame is about 33 MB (app/frames/loader.py).
    frame_cache_entries: int = Field(default=3, ge=1, le=5)
    # One upload or preparation parses at a time per process; others wait this long, then 503
    # with Retry-After PARSE_RETRY_AFTER_S.
    parse_wait_s: float = Field(default=10.0, gt=0, le=30, allow_inf_nan=False)
    parse_retry_after_s: int = Field(default=10, ge=1, le=60)
    # Rows in GET /api/datasets/{id}/preview (the response promises at most 50).
    preview_rows: int = Field(default=50, ge=1, le=50)
    # CSV exports that re-run a tool at once per instance (app/questions/export.py).
    rerun_slots: int = Field(default=2, ge=1, le=8)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_origins(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("cors_origins")
    @classmethod
    def _validate_origins(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("CORS_ORIGINS must list at least one origin")
        return [_check_origin(origin) for origin in value]

    @field_validator("admin_user_ids", mode="before")
    @classmethod
    def _parse_admins(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("supabase_jwt_secret")
    @classmethod
    def _validate_jwt_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("SUPABASE_JWT_SECRET must be at least 32 bytes (or unset)")
        return value

    @field_validator("supabase_url")
    @classmethod
    def _validate_supabase_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        parts = urlsplit(value)
        local_http = parts.scheme == "http" and parts.hostname in LOCAL_HOSTS
        if not parts.netloc or (parts.scheme != "https" and not local_http):
            raise ValueError("SUPABASE_URL must be an https URL (http only for localhost)")
        return value

    @model_validator(mode="after")
    def _check_same_project(self) -> Settings:
        """In production, DATABASE_URL and SUPABASE_URL must name the same Supabase project
        (TD-117): otherwise the API would check tokens against one project while reading and
        writing another's database. An address that names no recognisable project is refused
        too, because it cannot be checked. The messages name settings and project refs only,
        never a value."""
        if self.app_env != "production":
            return self
        url_ref = ref_from_supabase_url(self.supabase_url)
        if url_ref is None:
            raise ValueError(
                "SUPABASE_URL must be a Supabase project address (https://<ref>.supabase.co) "
                "in production"
            )
        db_ref = ref_from_database_url(self.database_url.get_secret_value())
        if db_ref is None:
            raise ValueError(
                "DATABASE_URL must be the Supabase pooler (user postgres.<ref>) or the direct "
                "address (db.<ref>.supabase.co) in production"
            )
        if db_ref != url_ref:
            # db_ref comes from the secret DATABASE_URL: it is shown only when it has the shape
            # of a real project ref, so a password pasted against the ref is never printed.
            named = (
                f"Supabase project {db_ref}"
                if PROJECT_REF.fullmatch(db_ref)
                else "a different project"
            )
            raise ValueError(
                f"DATABASE_URL names {named} but SUPABASE_URL names {url_ref}; "
                "both must name the same Supabase project"
            )
        return self

    @model_validator(mode="after")
    def _check_question_times(self) -> Settings:
        if self.question_wait_s <= self.question_deadline_s:
            raise ValueError("QUESTION_WAIT_S must be longer than QUESTION_DEADLINE_S")
        return self

    @model_validator(mode="after")
    def _check_shutdown_budget(self) -> Settings:
        """A planned budget, not a hard limit: SHUTDOWN_STATEMENT_S applies to each statement
        and marking questions failed runs one statement per unfinished question, so many
        unfinished questions can take longer. The check only refuses settings whose planned
        sequence could not fit even in the normal case."""
        parts = (
            GRACEFUL_SHUTDOWN_S,
            self.shutdown_wait_s,
            self.shutdown_db_wait_s,
            self.shutdown_statement_s,
            self.pool_close_s,
        )
        # Decimal(str(x)) so binary rounding cannot refuse a total of exactly the budget
        # (for example 1.9 + 1.1 + 1 + 1 + 4.3 in floats is 9.000000000000002).
        total = sum((Decimal(str(part)) for part in parts), Decimal(0))
        if total > SHUTDOWN_BUDGET_S:
            raise ValueError(
                f"shutdown times add up to {total} s: {GRACEFUL_SHUTDOWN_S} (graceful) + "
                f"SHUTDOWN_WAIT_S {self.shutdown_wait_s} + SHUTDOWN_DB_WAIT_S "
                f"{self.shutdown_db_wait_s} + SHUTDOWN_STATEMENT_S {self.shutdown_statement_s} "
                f"+ POOL_CLOSE_S {self.pool_close_s}; at most {SHUTDOWN_BUDGET_S} s fits Cloud "
                f"Run's {CLOUD_RUN_SHUTDOWN_S} s"
            )
        return self

    @property
    def question_lease_s(self) -> float:
        return self.question_deadline_s + self.question_lease_margin_s

    @property
    def jwt_issuer(self) -> str:
        return f"{self.supabase_url}/auth/v1"

    @property
    def jwks_url(self) -> str:
        return f"{self.supabase_url}/auth/v1/.well-known/jwks.json"

    @property
    def log_level(self) -> str:
        return "DEBUG" if self.app_env == "development" else "INFO"


@lru_cache
def get_settings() -> Settings:
    """Settings from the environment and .env; required values are validated here."""
    return Settings()  # type: ignore[call-arg]  # values come from the environment
