"""One question, from routing to the saved answer (PRD 10.6, step 5.1b).

Both message endpoints run this through app/questions/runner.py; progress(stage) reports the
stages (app/presentation/CLAUDE.md), which the streaming endpoint sends and the JSON endpoint
ignores. AI text is never streamed: it is sanitised (and answers grounded) first.

Call budget (owner, TD-042): at most 4 Claude calls per question: routing, one routing retry
(for no tool call, a cut-off reply or invalid arguments, whichever comes first), the
explanation and one regeneration. The client's own retries (429, 5xx) are separate and stay
inside the question's deadline (TD-041), which started when the question was claimed.

Before the tool has a result, a busy or unavailable API or the deadline fails the question
(llm_busy / llm_unavailable). After it, a slow or failed explanation gives the templated
answer. Every question that reached Claude is recorded as an analysis run with its telemetry
summed over all calls (FR-29); one that failed before an allowlisted tool was chosen uses
tool_name "no_tool". Nothing here logs question text, answers, data or keys.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from time import perf_counter
from typing import Any, Literal
from uuid import UUID

from anthropic.types.beta import BetaMessageParam, BetaToolUseBlock
from pydantic import BaseModel

from app.ai.client import ClaudeClient, LlmReply, LlmUsage
from app.ai.context import (
    BusinessProfile,
    RoutingInput,
    Turn,
    load_prompt,
    routing_context,
)
from app.ai.control_tools import (
    ASK_CLARIFICATION,
    MAX_MISSING_FIELDS,
    MAX_OPTIONS,
    AskClarificationParams,
    ReportUnsupportedParams,
)
from app.ai.deadline import Deadline
from app.ai.explain import Explanation, explain_result
from app.ai.tools import CONTROL_TOOLS, parse_tool_call, tool_definitions, wire_tools
from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import (
    DatasetContext,
    ParameterError,
    PeriodOutsideDataError,
    calendar_dates,
    date_column,
)
from app.analytics.periods import comparison_periods
from app.analytics.registry import TOOLS
from app.config import Settings
from app.db import Database
from app.db.repositories.analysis_runs import (
    NO_TOOL,
    NewAnalysisRun,
    RunStatus,
    RunTelemetry,
    stored_result,
)
from app.db.repositories.business_profiles import ProfileText
from app.db.repositories.messages import Claim, SavedTurn
from app.errors import (
    AppError,
    InvalidParametersError,
    LlmBusyError,
    LlmUnavailableError,
    NotFoundError,
    QuestionInProgressError,
)
from app.frames import FrameCache, LoadedDataset, load_dataset
from app.presentation.answer import StructuredAnswer
from app.presentation.format import present
from app.presentation.sanitize import sanitize_list, sanitize_text
from app.presentation.templates import fallback_text, outside_data_text
from app.questions.store import DbQuestionStore, QuestionRequest
from app.schemas.analysis import PresentedResult
from app.schemas.conversations import (
    TABLE_ROWS,
    Clarification,
    QuestionResponse,
    Stage,
    Unsupported,
)
from app.storage import StorageClient

logger = logging.getLogger(__name__)

MAX_CALLS = 4
ROUTING_SYSTEM = "routing_system.md"
ROUTING_RETRY = "routing_retry.md"
CONTROL_TEXT = 300
LABEL_TEXT = 120
LAST_RESULT_FIELDS = ("tool_name", "kind", "headline", "period")

Progress = Callable[[Stage], None]


@dataclass(frozen=True)
class QuestionJob:
    request: QuestionRequest
    claim: Claim
    dataset_id: UUID
    deadline: Deadline


@dataclass(frozen=True)
class Deps:
    settings: Settings
    database: Database
    storage: StorageClient
    frames: FrameCache
    store: DbQuestionStore
    client: ClaudeClient


@dataclass(frozen=True)
class Outcome:
    """The saved answer, or the error the client gets (Appendix C).

    explanation is telemetry for the evaluation (TD-053): its drafts hold Claude's text, so it
    stays in memory and is never logged, saved or sent (the endpoints read response and error
    only), and repr leaves it out. Never asdict, pickle or serialise an Outcome; the question
    runner drops explanation before a job keeps the outcome.
    """

    response: dict[str, Any] | None = None
    error: AppError | None = None
    explanation: Explanation | None = field(default=None, repr=False)


@dataclass
class _Tally:
    calls: list[LlmUsage] = field(default_factory=list)
    reached_claude: bool = False
    validation_retries: int = 0
    tool_name: str = NO_TOOL
    parameters: dict[str, Any] = field(default_factory=dict)
    tool_ms: int | None = None
    grounding_passed: bool | None = None
    explanation_source: Literal["ai", "template"] | None = None


@dataclass(frozen=True)
class _Routed:
    kind: Literal["result", "control", "text", "invalid", "refusal", "outside"]
    name: str | None = None
    params: BaseModel | None = None
    result: ToolResult | None = None
    text: str = ""
    outside: PeriodOutsideDataError | None = None


@dataclass(frozen=True)
class _Answer:
    """What the question produced, before it is saved."""

    kind: Literal["answer", "clarification", "unsupported"]
    status: RunStatus
    answer: StructuredAnswer | None = None
    clarification: Clarification | None = None
    unsupported: Unsupported | None = None
    result: PresentedResult | None = None
    stored_result: dict[str, Any] | None = None


def answer_question(job: QuestionJob, deps: Deps, progress: Progress) -> Outcome:
    """Run one claimed question to its saved answer or its recorded failure."""
    return _Question(job, deps, progress).run()


class _Question:
    def __init__(self, job: QuestionJob, deps: Deps, progress: Progress) -> None:
        self.job = job
        self.req = job.request
        self.deps = deps
        self.progress = progress
        self.tally = _Tally()
        self.loaded: LoadedDataset | None = None
        self.explanation: Explanation | None = None

    # ----- the flow -----

    def run(self) -> Outcome:
        try:
            self.progress("understanding")
            self.loaded = load_dataset(
                database=self.deps.database,
                storage=self.deps.storage,
                cache=self.deps.frames,
                user_id=self.req.user_id,
                dataset_id=self.job.dataset_id,
            )
            history = self.deps.store.history(self.req, self.job.dataset_id)
            routed = self._route(self._routing_input(self.loaded, history.turns, history.profile))
            answer = self._answer(routed)
        except AppError as exc:
            return self._failed(exc)
        except Exception:
            logger.exception("question failed unexpectedly")
            return self._failed(AppError())
        return self._save(answer)

    # ----- routing -----

    def _route(self, routing: RoutingInput) -> _Routed:
        system = load_prompt(ROUTING_SYSTEM)
        tools = tool_definitions()
        types = {c.column_name: c.inferred_type for c in self._loaded.columns}
        messages: list[BetaMessageParam] = [{"role": "user", "content": routing_context(routing)}]
        self.progress("choosing")
        while True:
            reply = self._call(system=system, messages=messages, tools=tools)
            self._new_attempt()
            if reply.kind == "refusal":
                return _Routed("refusal")
            retry = self.tally.validation_retries == 0
            calls = reply.tool_calls()
            if reply.kind == "incomplete":
                if not retry:
                    raise LlmUnavailableError
                self.tally.validation_retries = 1  # the same request once more
                continue
            if not calls:
                if not retry:
                    return _Routed("text", text=reply.text())
                self.tally.validation_retries = 1
                # A reply with no text or tool call is not sent back: the API rejects an
                # empty assistant turn, so the nudge follows the question directly.
                turn = _assistant(reply)
                messages += [*([turn] if _has_content(reply) else []), _nudge()]
                continue
            first = calls[0]
            if first.name in wire_tools():
                self.tally.tool_name = first.name
            try:
                return self._use(first, types)
            except InvalidParametersError as exc:
                if not retry:
                    return _Routed("invalid", name=first.name)
                self.tally.validation_retries = 1
                messages += [_assistant(reply), _tool_errors(calls, exc.message)]

    def _new_attempt(self) -> None:
        """Forget the previous routing attempt, so a run never mixes two tool calls."""
        self.tally.tool_name = NO_TOOL
        self.tally.parameters = {}
        self.tally.tool_ms = None

    def _use(self, call: BetaToolUseBlock, types: dict[str, str]) -> _Routed:
        self.progress("validating")
        name, params = parse_tool_call(call.name, call.input, types)
        if name in CONTROL_TOOLS:
            return _Routed("control", name=name, params=params)
        self.tally.parameters = params.model_dump(mode="json", exclude_none=True)
        self.progress("calculating")
        loaded = self._loaded
        ctx = ToolContext(
            DatasetContext(columns=loaded.columns, frame=loaded.frame),
            dataset_id=loaded.version.dataset_id,
            version_id=loaded.version.version_id,
            time_zone=loaded.business.time_zone,
        )
        started = perf_counter()
        try:
            result = TOOLS[name].run(params, ctx)
        except PeriodOutsideDataError as exc:
            # The app answers itself (TD-057): no number, no retry, no explanation call.
            return _Routed("outside", name=name, params=params, outside=exc)
        finally:
            self.tally.tool_ms = int((perf_counter() - started) * 1000)
        return _Routed("result", name=name, params=params, result=result)

    def _call(
        self, *, system: str, messages: Sequence[BetaMessageParam], tools: Sequence[Any]
    ) -> LlmReply:
        if len(self.tally.calls) >= MAX_CALLS:  # pragma: no cover - the flow never gets here
            raise RuntimeError("Claude call budget exceeded")
        self.tally.reached_claude = True
        reply = self.deps.client.create(
            system=system, messages=messages, tools=tools, deadline=self.job.deadline
        )
        self.tally.calls.append(reply.usage)
        return reply

    # ----- the answer -----

    def _answer(self, routed: _Routed) -> _Answer:
        locale = self._loaded.business.locale
        if routed.kind == "refusal":
            return _Answer(
                "unsupported",
                "unsupported",
                unsupported=Unsupported(
                    reason=fallback_text("decline", locale),
                    suggested_alternative=fallback_text("decline.alternative", locale),
                ),
            )
        if routed.kind == "outside":
            assert routed.outside is not None  # noqa: S101 - kind "outside" always has one
            error = routed.outside
            reason, alternative = outside_data_text(
                error.periods, error.data_start, error.data_end, locale
            )
            return _Answer(
                "unsupported",
                "unsupported",
                unsupported=Unsupported(reason=reason, suggested_alternative=alternative),
            )
        if routed.kind == "invalid":
            return _clarify(fallback_text("rephrase", locale))
        if routed.kind == "text":
            return _clarify(sanitize_text(routed.text, max_chars=CONTROL_TEXT), locale)
        if routed.kind == "control":
            return self._control(routed)
        assert routed.result is not None  # noqa: S101 - kind "result" always has one
        return self._explained(routed.result)

    def _control(self, routed: _Routed) -> _Answer:
        locale = self._loaded.business.locale
        if routed.name == ASK_CLARIFICATION:
            assert isinstance(routed.params, AskClarificationParams)  # noqa: S101
            options = sanitize_list(
                list(routed.params.options), max_items=MAX_OPTIONS, max_chars=LABEL_TEXT
            )
            question = sanitize_text(routed.params.question, max_chars=CONTROL_TEXT)
            return _clarify(question, locale, options)
        assert isinstance(routed.params, ReportUnsupportedParams)  # noqa: S101
        reason = sanitize_text(routed.params.reason, max_chars=CONTROL_TEXT)
        return _Answer(
            "unsupported",
            "unsupported",
            unsupported=Unsupported(
                reason=reason or fallback_text("decline", locale),
                missing_fields=[
                    f
                    for f in sanitize_list(
                        list(routed.params.missing_fields),
                        max_items=MAX_MISSING_FIELDS,
                        max_chars=LABEL_TEXT,
                    )
                    if f
                ],
                suggested_alternative=sanitize_text(
                    routed.params.suggested_alternative, max_chars=CONTROL_TEXT
                ),
            ),
        )

    def _explained(self, result: ToolResult) -> _Answer:
        loaded = self._loaded
        types = {c.column_name: c.inferred_type for c in loaded.columns}
        presented = present(result, loaded.business.locale, loaded.business.currency, types)
        self.progress("explaining")
        explained = explain_result(
            self.deps.client,
            self.req.content,
            presented,
            deadline=self.job.deadline,
            on_check=lambda: self.progress("checking"),
        )
        self.explanation = explained
        self.tally.calls.extend(explained.calls)
        source = explained.answer.explanation_source
        self.tally.explanation_source = source
        grounding_failed = any(f.startswith("grounding") for f in explained.failures)
        self.tally.grounding_passed = source == "ai" or (False if grounding_failed else None)
        return _Answer(
            "answer",
            "success",
            answer=explained.answer,
            result=presented,
            stored_result=stored_result(result),
        )

    # ----- saving -----

    def _save(self, answer: _Answer) -> Outcome:
        store = self.deps.store
        run = self._run(answer.status, answer)
        try:
            saved = store.finish(
                self.req, self.job.claim, run, lambda r, a: self._response(answer, r, a)
            )
        except NotFoundError as exc:  # the dataset was deleted meanwhile; question failed
            return self._outcome(error=exc)
        except Exception as exc:
            logger.exception("could not save the answer")
            self._record_failure(None)
            return self._outcome(error=exc if isinstance(exc, AppError) else AppError())
        if saved is not None:
            return self._outcome(response=saved.answer_json)
        # The claim was lost (taken over after the lease, or failed at shutdown): never send
        # an answer that was not saved.
        existing = store.lookup(self.req)
        if existing is not None:
            return self._outcome(response=existing)
        return self._outcome(error=QuestionInProgressError())

    def _outcome(
        self, response: dict[str, Any] | None = None, error: AppError | None = None
    ) -> Outcome:
        return Outcome(response=response, error=error, explanation=self.explanation)

    def _response(
        self, answer: _Answer, run_id: UUID, answer_id: UUID
    ) -> tuple[str, dict[str, Any]]:
        result, total = _capped_table(answer.result)
        result, truncated = _capped_data(result)
        response = QuestionResponse(
            kind=answer.kind,
            conversation_id=self.req.conversation_id,
            user_message_id=self.job.claim.message_id,
            message_id=answer_id,
            analysis_run_id=run_id,
            answer=answer.answer,
            clarification=answer.clarification,
            unsupported=answer.unsupported,
            result=result,
            table_rows_total=total,
            data_lists_truncated=truncated,
            explanation_source=answer.answer.explanation_source if answer.answer else None,
        )
        return _plain_text(answer), response.model_dump(mode="json")

    def _run(self, status: RunStatus, answer: _Answer | None = None) -> NewAnalysisRun:
        t = self.tally
        tool = t.tool_name
        if answer is not None and answer.kind == "clarification" and tool not in wire_tools():
            tool = NO_TOOL
        chart = (
            answer.result.chart_spec.model_dump(mode="json")
            if answer is not None and answer.result is not None
            else None
        )
        return NewAnalysisRun(
            version_id=self._loaded.version.version_id,
            tool_name=tool,
            parameters=t.parameters if tool in TOOLS else {},
            status=status,
            result=answer.stored_result if answer is not None else None,
            chart_spec=chart,
            tool_ms=t.tool_ms,
            conversation_id=self.req.conversation_id,
            telemetry=self._telemetry(),
        )

    def _telemetry(self) -> RunTelemetry:
        calls = self.tally.calls
        costs = [c.est_cost_usd for c in calls if c.est_cost_usd is not None]
        return RunTelemetry(
            model=self.deps.client.model,
            effort=self.deps.client.effort,
            prompt_version=self.deps.settings.prompt_version,
            input_tokens=sum(
                c.input_tokens + c.cache_read_tokens + c.cache_write_tokens for c in calls
            ),
            output_tokens=sum(c.output_tokens for c in calls),
            est_cost_usd=sum(costs, Decimal(0)) if len(costs) == len(calls) else None,
            llm_ms=sum(c.llm_ms for c in calls),
            validation_retries=self.tally.validation_retries,
            grounding_passed=self.tally.grounding_passed,
            explanation_source=self.tally.explanation_source,
        )

    def _failed(self, error: AppError) -> Outcome:
        logger.warning(
            "question failed",
            extra={"fields": {"code": error.code, "calls": len(self.tally.calls)}},
        )
        self._record_failure(error)
        return self._outcome(error=error)

    def _record_failure(self, error: AppError | None) -> None:
        run = self._run("failed") if self.tally.reached_claude and self.loaded else None
        try:
            self.deps.store.fail(self.req, self.job.claim, run)
        except Exception:
            # The database is unreachable: the question stays pending until its lease ends,
            # then a retry may run it again.
            logger.exception("could not record the failed question")

    @property
    def _loaded(self) -> LoadedDataset:
        assert self.loaded is not None  # noqa: S101 - set before any step that needs it
        return self.loaded

    # ----- context -----

    def _routing_input(
        self, loaded: LoadedDataset, turns: list[SavedTurn], profile: ProfileText | None
    ) -> RoutingInput:
        business = loaded.business
        return RoutingInput(
            question=self.req.content,
            business=(
                BusinessProfile(
                    business_name=profile.business_name,
                    business_type=profile.business_type,
                    industry=profile.industry,
                    sales_channels=profile.sales_channels,
                    country=profile.country,
                    region=profile.region,
                    currency=business.currency,
                    locale=business.locale,
                    time_zone=business.time_zone,
                    product_categories=profile.product_categories,
                    goals=profile.goals,
                )
                if profile is not None
                else BusinessProfile(
                    currency=business.currency,
                    locale=business.locale,
                    time_zone=business.time_zone,
                )
            ),
            dataset_name=loaded.version.name,
            row_count=loaded.version.row_count or len(loaded.frame),
            columns=loaded.columns,
            anchor_date=_anchor(loaded),
            samples=_samples(loaded.version.profile_json),
            turns=[Turn(role=t.role, text=t.content) for t in turns],
            last_result=_last_result(turns),
            # The same resolver, date column and anchor setting as the tools (ToolContext's
            # default anchor, "data").
            periods=comparison_periods(
                DatasetContext(columns=loaded.columns, frame=loaded.frame),
                time_zone=business.time_zone,
            ),
        )


# ----- helpers -----


def _clarify(question: str, locale: str = "en-CA", options: list[str] | None = None) -> _Answer:
    if not question:
        question = fallback_text("rephrase", locale)
    return _Answer(
        "clarification",
        "clarification",
        clarification=Clarification(question=question, options=[o for o in options or [] if o]),
    )


def _plain_text(answer: _Answer) -> str:
    if answer.answer is not None:
        return answer.answer.plain_text()
    if answer.clarification is not None:
        return "\n".join([answer.clarification.question, *answer.clarification.options])
    assert answer.unsupported is not None  # noqa: S101 - one of the three is always set
    u = answer.unsupported
    return "\n".join(
        p for p in (u.reason, ", ".join(u.missing_fields), u.suggested_alternative) if p
    )


def _assistant(reply: LlmReply) -> BetaMessageParam:
    """The reply as an assistant turn (thinking blocks with their signatures, text, tools)."""
    content: list[Any] = []
    for block in reply.message.content:
        if block.type == "thinking":
            content.append(
                {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
            )
        elif block.type == "redacted_thinking":
            content.append({"type": "redacted_thinking", "data": block.data})
        elif block.type == "text" and block.text.strip():  # the API rejects empty text
            content.append({"type": "text", "text": block.text})
        elif block.type == "tool_use":
            content.append(
                {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
            )
    return {"role": "assistant", "content": content}


def _has_content(reply: LlmReply) -> bool:
    """Whether a reply has non-empty text or a tool call (thinking alone may be dropped)."""
    return any(
        block.type == "tool_use" or (block.type == "text" and block.text.strip())
        for block in reply.message.content
    )


def _nudge() -> BetaMessageParam:
    return {"role": "user", "content": load_prompt(ROUTING_RETRY)}


def _tool_errors(calls: list[BetaToolUseBlock], message: str) -> BetaMessageParam:
    """One error result per tool call: the first names the problem (paths only)."""
    results: list[Any] = []
    for i, call in enumerate(calls):
        text = message if i == 0 else "Not run: call exactly one tool."
        results.append(
            {"type": "tool_result", "tool_use_id": call.id, "content": text, "is_error": True}
        )
    return {"role": "user", "content": results}


def _anchor(loaded: LoadedDataset) -> date | None:
    try:
        column = date_column(DatasetContext(columns=loaded.columns, frame=loaded.frame))
    except ParameterError:
        return None
    latest = calendar_dates(loaded.frame[column.column_name]).max()
    return None if latest is None or latest != latest else latest.date()


def _samples(profile_json: dict[str, Any] | None) -> dict[str, list[Any]]:
    columns = (profile_json or {}).get("columns")
    if not isinstance(columns, list):
        return {}
    samples: dict[str, list[Any]] = {}
    for column in columns:
        if isinstance(column, dict) and isinstance(column.get("name"), str):
            values = column.get("sample_values")
            samples[column["name"]] = list(values) if isinstance(values, list) else []
    return samples


def _last_result(turns: list[SavedTurn]) -> str | None:
    """A short summary of the previous answer (tool, kind, headline, period)."""
    for turn in reversed(turns):
        saved = turn.answer_json
        if turn.role != "assistant" or not saved:
            continue
        result = saved.get("result") or {}
        summary = {
            "tool_name": result.get("tool_name"),
            "kind": saved.get("kind"),
            "headline": (saved.get("answer") or {}).get("headline"),
            "period": (result.get("display") or {}).get("date_range"),
        }
        return json.dumps({k: summary[k] for k in LAST_RESULT_FIELDS if summary[k]})
    return None


def _capped_table(result: PresentedResult | None) -> tuple[PresentedResult | None, int | None]:
    """The result with at most TABLE_ROWS display-table rows, and the full row count."""
    if result is None or result.display.table is None:
        return result, None
    table = result.display.table
    total = len(table.rows)
    if total <= TABLE_ROWS:
        return result, total
    display = result.display.model_copy(
        update={"table": table.model_copy(update={"rows": table.rows[:TABLE_ROWS]})}
    )
    return result.model_copy(update={"display": display}), total


def _chart_lists(result: PresentedResult) -> set[str]:
    """The data lists a chart is drawn from: rows holding its x and y keys, or scatter points."""
    chart = result.chart_spec
    data = result.data
    if chart.type in ("kpi", "table") or not isinstance(data, dict):
        return set()
    if chart.type == "scatter":
        return {"points"}
    keys = {k for k in (chart.x, chart.y) if k is not None}
    if not keys:  # nothing names the chart's rows: no list is exempt (security review L3)
        return set()
    return {
        name
        for name, value in data.items()
        if isinstance(value, list)
        and any(isinstance(item, dict) and keys <= item.keys() for item in value)
    }


def _capped_data(result: PresentedResult | None) -> tuple[PresentedResult | None, list[str]]:
    """The result with its long data lists cut to TABLE_ROWS items, as stored runs keep them.

    The lists a chart is drawn from stay whole. Returns the names of the shortened lists.
    """
    if result is None or not isinstance(result.data, dict):
        return result, []
    whole = _chart_lists(result)
    long = sorted(
        name
        for name, value in result.data.items()
        if isinstance(value, list) and len(value) > TABLE_ROWS and name not in whole
    )
    if not long:
        return result, []
    data = {k: v[:TABLE_ROWS] if k in long else v for k, v in result.data.items()}
    return result.model_copy(update={"data": data}), long


__all__ = ["Deps", "LlmBusyError", "Outcome", "QuestionJob", "answer_question"]
