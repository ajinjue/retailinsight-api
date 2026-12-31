"""The evaluation's world: the real orchestrator over in-memory stand-ins (no Supabase).

The database is tests/fakes.FakeDatasetDb, swapped in for psycopg_pool's ConnectionPool (so
app/db's real repositories run), and Storage is tests/fakes.FakeStorage behind an httpx
MockTransport. The settings point Supabase at unroutable addresses (eval.invalid), so even a
stand-in that was not swapped in could not reach a real project. Only the Claude client is
real, and only in a --live run; otherwise it is a recorded or a scripted transport.

Probe instruments one question: it wraps the client's create() (every call's usage, tool
calls, raw reply and API error) and reads the orchestrator's Outcome.explanation (each checked
draft's failure kind, rejected words and text, and the final explanation source; TD-053).
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from unittest import mock

import anthropic
import httpx2

import app.db.pool
from app.ai.client import ClaudeClient, LlmReply
from app.ai.deadline import Deadline
from app.ai.explain import Explanation
from app.ai.grounding import loggable_words
from app.ai.orchestrator import Deps, QuestionJob, answer_question
from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import DatasetContext
from app.analytics.registry import run_tool
from app.config import Settings
from app.db import Database
from app.db.repositories.datasets import (
    NewDataset,
    NewPreparedVersion,
    create_dataset_with_version,
    create_prepared_version,
    get_owned_dataset,
    list_columns,
)
from app.errors import AppError
from app.frames import FrameCache, LoadedDataset, load_dataset
from app.frames.loader import read_parquet_frame
from app.ingestion.csv_reader import read_csv
from app.ingestion.pipeline import to_parquet
from app.preparation.enrich.place import resolve
from app.preparation.enrich.registry import EnrichSettings
from app.preparation.numbers import currency_rule
from app.preparation.runner import prepare, profile_result, validate_steps
from app.presentation.derived import derivations_of
from app.presentation.format import present
from app.profiling import profile_table
from app.questions.slots import SlotPool
from app.questions.store import DbQuestionStore, QuestionRequest
from app.schemas.analysis import PresentedResult
from app.schemas.preparation import (
    AddCalendarFeatures,
    AddDateParts,
    AddGrossMargin,
    AddNetSales,
)
from app.storage import StorageClient
from eval.clock import EVAL_TODAY, noon
from tests.fakes import FakeDatasetDb, FakeStorage
from tests.questions.helpers import seed_conversation

UNROUTABLE_SUPABASE = "https://eval.invalid"
UNROUTABLE_DATABASE = "postgresql://eval:eval@eval.invalid:5432/eval"  # noqa: S105 - not a secret
OFFLINE_KEY = "eval-offline-not-a-key"
HIGH_CAP = 100_000  # the daily caps never stop an evaluation run (one user asks every item)


def eval_settings(*, api_key: str = OFFLINE_KEY, model: str, effort: str) -> Settings:
    """Settings for the stand-ins: Supabase unroutable; model and effort as asked."""
    return Settings(
        _env_file=None,
        app_env="test",
        cors_origins="http://localhost:8080",
        supabase_url=UNROUTABLE_SUPABASE,
        supabase_secret_key="eval-not-a-key",  # noqa: S106 - a placeholder, never used
        database_url=UNROUTABLE_DATABASE,
        anthropic_api_key=api_key,
        anthropic_model=model,
        llm_effort=effort,
        daily_questions_registered=HIGH_CAP,
        daily_questions_guest=HIGH_CAP,
        global_daily_questions=HIGH_CAP,
    )


# ----- datasets -----


_PROFILED: dict[str, Any] = {}


def _profiled(csv: bytes, settings: Settings) -> Any:
    """Profiling the 20,000-line demo takes seconds: done once per file and process."""
    digest = hashlib.sha256(csv).hexdigest()
    if digest not in _PROFILED:
        _PROFILED[digest] = profile_table(read_csv(csv, settings))
    return _PROFILED[digest]


@dataclass
class World:
    """One user, one ready dataset and its business profile, in memory."""

    name: str
    settings: Settings
    db: FakeDatasetDb
    database: Database
    storage: StorageClient
    frames: FrameCache
    store: DbQuestionStore
    user_id: uuid.UUID
    dataset_id: uuid.UUID
    locale: str
    # The day questions are asked on (eval/clock.py): relative periods are the real calendar,
    # so the evaluation pins it; run_item sets each item's own.
    today: date = EVAL_TODAY

    def loaded(self) -> LoadedDataset:
        return load_dataset(
            database=self.database,
            storage=self.storage,
            cache=self.frames,
            user_id=self.user_id,
            dataset_id=self.dataset_id,
        )

    def context(self) -> ToolContext:
        loaded = self.loaded()
        return ToolContext(
            DatasetContext(columns=loaded.columns, frame=loaded.frame),
            dataset_id=loaded.version.dataset_id,
            version_id=loaded.version.version_id,
            time_zone=loaded.business.time_zone,
            anchor="today",
            today=self.today,
        )

    def run(self, tool: str, params: dict[str, Any]) -> ToolResult:
        """The tool on this dataset, exactly as the orchestrator runs it (no Claude call)."""
        return run_tool(tool, params, self.context())

    def present(self, result: ToolResult) -> PresentedResult:
        loaded = self.loaded()
        types = {c.column_name: c.inferred_type for c in loaded.columns}
        return present(
            result,
            loaded.business.locale,
            loaded.business.currency,
            types,
            derivations_of(loaded.columns),
        )

    def deps(self, client: ClaudeClient) -> Deps:
        asked = noon(self.today)
        return Deps(
            self.settings,
            self.database,
            self.storage,
            self.frames,
            self.store,
            client,
            clock=lambda: asked,
        )

    def close(self) -> None:
        self.database.close()


def build_world(
    name: str,
    csv: bytes,
    settings: Settings,
    *,
    locale: str = "en-CA",
    profile: tuple[object, ...] | None = None,
    enriched: bool = False,
) -> World:
    """One user's dataset; enriched: its version 2 made by Enrich (date parts and calendar
    features for Canada, Ontario) through the same runner and repository as the apply route,
    as the public demo will be."""
    db = FakeDatasetDb()
    with mock.patch.object(app.db.pool, "ConnectionPool", db):
        database = Database(settings)
        storage = FakeStorage()
        client = StorageClient(settings, transport=storage.transport())
        profiled = _profiled(csv, settings)
        user_id, dataset_id, version_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        new = NewDataset(
            dataset_id=dataset_id,
            version_id=version_id,
            name=f"eval {name}",
            original_filename=f"{name}.csv",
            file_type="csv",
            original_path=f"datasets/{user_id}/{dataset_id}/original.csv",
            parquet_path=f"datasets/{user_id}/{dataset_id}/v1.parquet",
            file_size_bytes=len(csv),
            profile=profiled.profile,
        )
        with database.connection() as conn:  # the pool is created here, from the stand-in
            create_dataset_with_version(conn, user_id=user_id, new=new)
    storage.objects[new.parquet_path] = to_parquet(profiled)
    db.state.business[user_id] = ("America/Toronto", locale, "CAD", *DEMO_PLACE)
    if enriched:
        _enrich(database, storage, profiled, user_id, dataset_id, locale)
    if profile is not None:
        db.state.profile_text[user_id] = profile
    return World(
        name,
        settings,
        db,
        database,
        client,
        FrameCache(settings.frame_cache_entries),
        DbQuestionStore(database, settings),
        user_id,
        dataset_id,
        locale,
    )


DEMO_PLACE = ("Canada", "Ontario")  # the demo business profile's country and region


def _enrich(
    database: Database,
    storage: FakeStorage,
    profiled: Any,
    user_id: uuid.UUID,
    dataset_id: uuid.UUID,
    locale: str,
) -> None:
    """Version 2: date parts, calendar features, net sales (sales_amount - discount_amount) and
    gross margin on net sales, applied as the route applies them (owner decisions 2026-12-22
    and 2026-12-23)."""
    with database.connection() as conn:
        base = get_owned_dataset(conn, user_id=user_id, dataset_id=dataset_id)
        if base is None or base.parquet_path is None:
            raise RuntimeError("the eval dataset was not stored")
        columns = list_columns(conn, user_id=user_id, version=base)
    frame = read_parquet_frame(storage.objects[base.parquet_path])
    settings = EnrichSettings(resolve(*DEMO_PLACE), locale, 100, 2_000_000, "CAD")
    steps: list[Any] = [
        AddDateParts(operation="add_date_parts", column="transaction_date"),
        AddCalendarFeatures(operation="add_calendar_features", column="transaction_date"),
        AddNetSales(
            operation="add_net_sales",
            column="sales_amount",
            discount_column="discount_amount",
            definition="subtract_discount",
        ),
        AddGrossMargin(
            operation="add_gross_margin", column="sales_amount", cost_column="cost_amount"
        ),
    ]
    validate_steps(steps, columns, frame, settings)
    prepared = prepare(frame, steps, currency_rule("CAD", locale), columns, settings)
    result = profile_result(prepared.frame, profiled.profile, prepared.derived_types())
    version_id = uuid.uuid4()
    key = f"datasets/{user_id}/{dataset_id}/versions/{version_id}.parquet"
    storage.objects[key] = to_parquet(result)
    new = NewPreparedVersion(
        version_id=version_id,
        base=base,
        parquet_path=key,
        file_size_bytes=len(storage.objects[key]),
        profile=result.profile,
        prep_steps=[],
        derived=prepared.derivations,
        roles=prepared.derived_roles(),
    )
    with database.connection() as conn:
        if create_prepared_version(conn, user_id=user_id, new=new) is None:
            raise RuntimeError("the enriched eval version was not stored")


# ----- clients -----


def claude_client(
    settings: Settings, transport: httpx2.BaseTransport | None = None
) -> ClaudeClient:
    """The app's client; with a transport, nothing leaves the process."""
    if transport is None:
        return ClaudeClient(settings)
    http = anthropic.DefaultHttpxClient(transport=transport)
    return ClaudeClient(settings, http_client=http)


def message_response(body: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(
        200,
        content=json.dumps(body).encode("utf-8"),
        headers={"content-type": "application/json", "request-id": "req_eval"},
    )


class ReplayTransport(httpx2.BaseTransport):
    """Answers each request with the next recorded reply (a cassette)."""

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        if not self.replies:
            raise httpx2.ConnectError("the cassette has no more replies")
        return message_response(self.replies.pop(0))


Responder = Callable[[dict[str, Any]], dict[str, Any]]


class ScriptedTransport(httpx2.BaseTransport):
    """Answers from a function of the request body (free, deterministic)."""

    def __init__(self, respond: Responder) -> None:
        self.respond = respond
        self.requests: list[dict[str, Any]] = []

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content.decode("utf-8"))
        self.requests.append(body)
        return message_response(self.respond(body))


# ----- instrumentation -----


TRANSIENT = "transient"
FATAL = "fatal"


@dataclass(frozen=True)
class ApiError:
    kind: str  # rate_limit, overloaded, timeout, network, server, deadline, auth, ...
    severity: str  # transient (the item is an "error") or fatal (the run stops)
    status: int | None = None


# SDK error class -> (kind, severity), most specific first.
_ERRORS: tuple[tuple[type[BaseException], str, str], ...] = (
    (anthropic.RateLimitError, "rate_limit", TRANSIENT),
    (anthropic.OverloadedError, "overloaded", TRANSIENT),
    (anthropic.APITimeoutError, "timeout", TRANSIENT),
    (anthropic.APIConnectionError, "network", TRANSIENT),
    (anthropic.InternalServerError, "server", TRANSIENT),
    (anthropic.AuthenticationError, "auth", FATAL),
    (anthropic.PermissionDeniedError, "auth", FATAL),
)
_STATUSES = {402: ("billing", FATAL), 408: ("server", TRANSIENT), 409: ("server", TRANSIENT)}


def classify(exc: BaseException) -> ApiError:
    """Which API failure an Appendix C error came from (its __cause__ is the SDK's error).

    Rate limits, overloads, timeouts, network and server errors are transient: the item is
    recorded as "error", never as a wrong answer. Authentication, billing, invalid requests
    and any other refusal are fatal: the run stops at once.
    """
    cause = exc.__cause__
    if cause is None:  # the question's deadline left no time for another call
        return ApiError("deadline", TRANSIENT)
    status = getattr(cause, "status_code", None)
    for error_class, kind, severity in _ERRORS:
        if isinstance(cause, error_class):
            return ApiError(kind, severity, status)
    if status in _STATUSES:
        kind, severity = _STATUSES[status]
        return ApiError(kind, severity, status)
    if isinstance(cause, anthropic.BadRequestError):
        return ApiError("invalid_request", FATAL, status)
    return ApiError("api_error", FATAL, status)


@dataclass
class Call:
    kind: str  # routing or explanation
    reply_kind: str  # ok, refusal, incomplete
    tool_calls: list[str]
    usage: dict[str, Any]
    message: dict[str, Any]


# A draft's text is kept in the result file only (never logged), so a rejected wording can be
# read later instead of guessed (owner, 2026-12-16). The evaluation uses demo data only.
RAW_DRAFT_CHARS = 4000


@dataclass
class Draft:
    reason: str  # "" when accepted
    problems: list[dict[str, str]]  # grounding problems: kind and text
    loggable_words: list[str]
    fields: dict[str, Any] | None  # headline, details, caveats as drafted (None if not JSON)
    raw: str = ""  # the draft as Claude wrote it, capped at RAW_DRAFT_CHARS (demo data only)


@dataclass
class Probe:
    calls: list[Call] = field(default_factory=list)
    errors: list[ApiError] = field(default_factory=list)
    drafts: list[Draft] = field(default_factory=list)
    explanation: dict[str, Any] | None = None

    @contextmanager
    def watching(self, client: ClaudeClient) -> Iterator[None]:
        original_create = client.create

        def create(**kwargs: Any) -> LlmReply:
            kind = "routing" if kwargs.get("tools") else "explanation"
            try:
                reply = original_create(**kwargs)
            except AppError as exc:
                self.errors.append(classify(exc))
                raise
            self.calls.append(
                Call(
                    kind,
                    reply.kind,
                    [b.name for b in reply.tool_calls()],
                    {
                        "input_tokens": reply.usage.input_tokens,
                        "output_tokens": reply.usage.output_tokens,
                        "cache_read_tokens": reply.usage.cache_read_tokens,
                        "cache_write_tokens": reply.usage.cache_write_tokens,
                        "est_cost_usd": str(reply.usage.est_cost_usd)
                        if reply.usage.est_cost_usd is not None
                        else None,
                        "llm_ms": reply.usage.llm_ms,
                        "model_served": reply.usage.model_served,
                        "fallback_used": reply.usage.fallback_used,
                    },
                    reply.message.model_dump(mode="json"),
                )
            )
            return reply

        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(client, "create", create))
            yield

    def read(self, explained: Explanation | None) -> None:
        """Each checked draft and the explanation's source, from Outcome.explanation."""
        if explained is None:
            return
        for draft in explained.drafts:
            try:
                fields = json.loads(draft.text)
            except json.JSONDecodeError:
                fields = None
            self.drafts.append(
                Draft(
                    draft.reason,
                    [{"kind": p.kind, "text": p.text} for p in draft.problems],
                    loggable_words(draft.problems),
                    fields if isinstance(fields, dict) else None,
                    draft.text[:RAW_DRAFT_CHARS],
                )
            )
        self.explanation = {
            "source": explained.answer.explanation_source,
            "failures": list(explained.failures),
            "calls": len(explained.calls),
        }


# ----- one question -----


@dataclass
class Asked:
    response: dict[str, Any] | None
    error_code: str | None
    run: dict[str, Any] | None
    wall_ms: int
    # Telemetry in memory (TD-053): the checked drafts, read by Probe.read.
    explanation: Explanation | None = field(default=None, repr=False)


def ask(world: World, question: str, client: ClaudeClient, conversation_id: uuid.UUID) -> Asked:
    """One question through the real orchestrator, as the message endpoints run it."""
    req = QuestionRequest(world.user_id, False, conversation_id, uuid.uuid4(), question)
    slots = SlotPool(1)
    claimed = world.store.claim(req, slots)
    if claimed.claim is None or claimed.dataset_id is None:  # pragma: no cover - caps are high
        raise RuntimeError("the evaluation question was not claimed")
    job = QuestionJob(
        req, claimed.claim, claimed.dataset_id, Deadline(world.settings.question_deadline_s)
    )
    started = time.perf_counter()
    try:
        outcome = answer_question(job, world.deps(client), lambda _stage: None)
    finally:
        if slots.in_use:
            slots.release()
    wall_ms = int((time.perf_counter() - started) * 1000)
    runs = [r for r in world.db.state.runs if r["conversation_id"] == conversation_id]
    return Asked(
        outcome.response,
        outcome.error.code if outcome.error is not None else None,
        runs[-1] if runs else None,
        wall_ms,
        outcome.explanation,
    )


def new_conversation(world: World) -> uuid.UUID:
    return seed_conversation(world.database, world.user_id, world.dataset_id)
