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

import dataclasses
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from time import perf_counter
from typing import Any, Literal
from uuid import UUID

from anthropic.types.beta import BetaMessageParam, BetaToolUseBlock
from pydantic import BaseModel

from app.ai.answers import (
    Answer,
    capped_data,
    capped_table,
    clarify,
    declined,
    plain_text,
)
from app.ai.client import ClaudeClient, LlmReply, LlmUsage
from app.ai.context import (
    RoutingInput,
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
from app.ai.grounding import Problem
from app.ai.grounding.control import (
    ControlFacts,
    check_clarification,
    refusal_problems,
    routing_facts,
)
from app.ai.literal_days import (
    Continuation,
    LiteralPeriodError,
    LiteralPeriods,
    imitates_literal_reply,
    judge,
    retry_message,
)
from app.ai.relative_periods import (
    Coverage,
    Plan,
    Reply,
    gate,
    imitates_reply,
    match,
    match_pair,
    plan_comparison,
    plan_single,
    read_click,
    starts_notes,
    unit_of,
)
from app.ai.routing_input import (
    QuestionDates,
    build_routing_input,
    data_coverage,
    literal_periods,
)
from app.ai.routing_messages import assistant_turn, has_content, nudge, tool_errors
from app.ai.tools import CONTROL_TOOLS, parse_tool_call, tool_definitions, wire_tools
from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import (
    BlankLabelFilterError,
    DatasetContext,
    DateRange,
    ParameterError,
    PeriodOutsideDataError,
    StaleColumn,
    StaleColumnError,
    resolve_date_range,
    resolve_time_zone,
)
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
from app.preparation.enrich.place import resolve
from app.preparation.enrich.registry import stale_columns
from app.presentation.calendar_notes import stale_text
from app.presentation.derived import derivations_of
from app.presentation.format import present
from app.presentation.sanitize import sanitize_list, sanitize_text
from app.presentation.templates import (
    blank_filter_text,
    fallback_text,
    literal_day_text,
    outside_data_text,
    with_notes,
)
from app.questions.store import DbQuestionStore, QuestionRequest, refundable
from app.schemas.conversations import (
    QuestionResponse,
    Stage,
    Unsupported,
)
from app.storage import StorageClient

logger = logging.getLogger(__name__)

MAX_CALLS = 4
ROUTING_SYSTEM = "routing_system.md"
CONTROL_TEXT = 300
LABEL_TEXT = 120

Progress = Callable[[Stage], None]


@dataclass(frozen=True)
class QuestionJob:
    request: QuestionRequest
    claim: Claim
    dataset_id: UUID
    deadline: Deadline


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Deps:
    settings: Settings
    database: Database
    storage: StorageClient
    frames: FrameCache
    store: DbQuestionStore
    client: ClaudeClient
    # The real clock: relative periods are the real calendar in the business time zone
    # (owner decisions 2026-12-16 and 2026-12-28). Read once per question; tests pin it
    # (here, or through _utc_now for the endpoints, which build Deps themselves).
    clock: Callable[[], datetime] = field(default=lambda: _utc_now())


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
    kind: Literal[
        "result",
        "control",
        "text",
        "invalid",
        "refusal",
        "outside",
        "literal",
        "blank",
        "stale",
        "relative",
    ]
    name: str | None = None
    params: BaseModel | None = None
    result: ToolResult | None = None
    text: str = ""
    outside: PeriodOutsideDataError | None = None
    literal: str | None = None  # kind "literal": the word whose real dates have no data
    stale: StaleColumn | None = None  # kind "stale": the holiday column built for another place
    reply: Reply | None = None  # kind "relative": the app's reply for periods without data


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
        # A clicked button of the literal-day or relative reply, or the literal words of the
        # question.
        self.continuation: Continuation | None = None
        self.literal: LiteralPeriods | None = None
        self.routing: RoutingInput | None = None  # what the routing call was sent
        self.now: datetime | None = None  # the question's one reading of the clock
        # Relative periods (app/ai/relative_periods.py): whether the question names them, a
        # clicked button an earlier turn kept the dates of, and the app's notes for the answer.
        self.relative = False
        self.earlier: Continuation | None = None
        self.notes: list[str] = []

    # ----- the flow -----

    def run(self) -> Outcome:
        try:
            self.progress("understanding")
            self.now = self.deps.clock()
            self.loaded = load_dataset(
                database=self.deps.database,
                storage=self.deps.storage,
                cache=self.deps.frames,
                user_id=self.req.user_id,
                dataset_id=self.job.dataset_id,
            )
            history = self.deps.store.history(self.req, self.job.dataset_id)
            self.continuation = read_click(self.req.content, history.turns)
            if self.continuation is None:
                found = gate(self.req.content, history.turns)
                self.relative, self.earlier = found.relative, found.earlier
            self.routing = self._routing_input(self.loaded, history.turns, history.profile)
            routed = self._route(self.routing)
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
                turn = assistant_turn(reply)
                messages += [*([turn] if has_content(reply) else []), nudge()]
                continue
            first = calls[0]
            if first.name in wire_tools():
                self.tally.tool_name = first.name
            try:
                return self._use(first, types)
            except InvalidParametersError as exc:
                if not retry:
                    return self._unusable(exc, first.name)
                self.tally.validation_retries = 1
                messages += [assistant_turn(reply), tool_errors(calls, exc.message)]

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
        loaded = self._loaded
        # New questions may not use a holiday column built for another place than the
        # profile's current one (compared as resolved codes); exports never check this.
        stale = stale_columns(
            loaded.columns, resolve(loaded.business.country, loaded.business.region)
        )
        data = DatasetContext(columns=loaded.columns, frame=loaded.frame, stale=stale)
        self.notes = []
        checked = self._check_period(name, params, data)
        if isinstance(checked, _Routed):
            return checked
        params = checked
        self.tally.parameters = params.model_dump(mode="json", exclude_none=True)
        self.progress("calculating")
        ctx = ToolContext(
            data,
            dataset_id=loaded.version.dataset_id,
            version_id=loaded.version.version_id,
            time_zone=loaded.business.time_zone,
            anchor="today",
            now=self._now,
        )
        started = perf_counter()
        try:
            result = TOOLS[name].run(params, ctx)
        except PeriodOutsideDataError as exc:
            # The app answers itself (TD-057): no number, no retry, no explanation call.
            return _Routed("outside", name=name, params=params, outside=exc)
        except BlankLabelFilterError as exc:
            # A filter on "(no category)" would match no row: the app answers itself, never
            # with $0 or "no rows" (TD-078).
            return _Routed("blank", name=name, params=params, text=exc.column)
        except StaleColumnError as exc:
            # A holiday column built for another place: no number; refresh it in Enrich.
            return _Routed("stale", name=name, params=params, stale=exc.stale)
        finally:
            self.tally.tool_ms = int((perf_counter() - started) * 1000)
        return _Routed("result", name=name, params=params, result=result)

    def _check_period(
        self, name: str, params: BaseModel, data: DatasetContext
    ) -> _Routed | BaseModel:
        """The routed periods against a clicked button, a literal word, the dates an earlier
        click kept, or the relative words of the question (relative_periods): the app's reply
        (kind "literal" or "relative"), a retry with the right dates (ParameterError), or the
        parameters to run (rewritten when relative periods are cut to the same days)."""
        sides = _date_ranges(params)
        ranges = [self._calendar_period(r, data) for r in sides]
        if self.continuation is not None:
            # A tool that takes no period runs as routed (code review).
            if sides and not _chose(ranges, self.continuation.periods):
                raise ParameterError(_chosen_message(self.continuation))
            return self._noted(params, ranges)
        if self.earlier is not None:
            self._check_earlier(ranges)
            return self._noted(params, ranges)
        if self.literal is not None:
            literal = self._check_literal(name, params, ranges)
            if literal is not None:
                return literal
        if self.relative and any(r is not None for r in ranges):
            planned = self._relative_plan(ranges, data)
            if planned is not None and planned.reply is not None:
                return _Routed("relative", name=name, params=params, reply=planned.reply)
            if planned is not None and list(planned.periods) != ranges:
                params = _with_periods(params, planned.periods)
                ranges = list(planned.periods)
            if planned is not None:
                self.notes.extend(planned.notes)
        return self._noted(params, ranges)

    def _check_literal(
        self, name: str, params: BaseModel, ranges: list[tuple[date, date] | None]
    ) -> _Routed | None:
        """A literal word's routed period (literal_days.judge): the app's buttons, a retry
        with the real dates (LiteralPeriodError), or None to go on."""
        assert self.literal is not None  # noqa: S101 - checked by the caller
        comparison = len(ranges) > 1
        values = [v for f in getattr(params, "filters", []) for v in _values(f.value)]
        judged = judge(
            self.literal,
            ranges,
            comparison=comparison,
            filter_values=values,
            retry_left=self.tally.validation_retries == 0,
            outlier=name == "outlier_check",
        )
        if judged.verdict == "buttons":
            return _Routed("literal", name=name, params=params, literal=judged.kind)
        if judged.verdict == "suspect":
            assert judged.kind is not None  # noqa: S101 - a suspect names its word
            period = self.literal.real[judged.kind]
            message = retry_message(judged.kind, self._question, period, comparison=comparison)
            raise LiteralPeriodError(message, judged.kind, comparison=comparison)
        return None

    def _check_earlier(self, ranges: list[tuple[date, date] | None]) -> None:
        """A question naming no period after a clicked button (owner review of PR #72): a
        follow-up keeps the clicked dates, a new question runs on all the data.

        Accepted at once: a tool without a period, or routed periods that are all clicked ones
        (with two clicked periods, a tool with one date range may use either). Otherwise the
        one routing retry asks for the clicked dates (a follow-up) or no date range (a new
        question). After the retry, no date range and other dates are accepted; only a
        relative period of the real calendar that was not clicked (going back to "this
        month", whose button was the reply) is still refused."""
        assert self.earlier is not None  # noqa: S101 - checked by the caller
        clicked = self.earlier.periods
        given = [r for r in ranges if r is not None]
        if not ranges or (given and all(r in clicked for r in given)):
            return
        if self.tally.validation_retries == 0:
            raise ParameterError(_earlier_message(self.earlier))
        if any(r not in clicked and match(r, self._today) for r in given):
            raise ParameterError(_earlier_message(self.earlier))

    def _relative_plan(
        self, ranges: list[tuple[date, date] | None], data: DatasetContext
    ) -> Plan | None:
        """The plan for relative periods (relative_periods), or None to run as routed. A
        routed period counted from the end of the data instead of today is sent back once."""
        coverage = data_coverage(self._loaded)
        if coverage is None:
            return None
        today, locale = self._today, self._loaded.business.locale
        cov = Coverage(*coverage, has_data=lambda p: self._has_data(p, data))
        planned: Plan | None = None
        if len(ranges) == 2 and ranges[0] is not None and ranges[1] is not None:
            pair = match_pair(ranges[0], ranges[1], today)
            planned = plan_comparison(pair, today, cov, locale) if pair is not None else None
        elif len(ranges) == 1 and ranges[0] is not None:
            named = match(ranges[0], today)
            planned = plan_single(named[0], cov, locale) if named else None
            if not named:
                self._refuse_data_anchor(ranges[0], coverage[1])
            return planned
        if planned is None:
            for period in ranges:
                if period is not None and not match(period, today):
                    self._refuse_data_anchor(period, coverage[1])
        return planned

    def _refuse_data_anchor(self, period: tuple[date, date], data_end: date) -> None:
        """A routed period that is a relative period counted from the end of the data (the
        rule before 2026-12-28) gets the one routing retry, told today's date."""
        if self.tally.validation_retries != 0 or data_end == self._today:
            return
        if match(period, data_end):
            raise ParameterError(
                "Invalid parameters: relative periods are the real calendar, counted from "
                f"today ({self._today.isoformat()}, the dataset context's today), never from "
                "the end of the data. Use the presets or the dates in periods."
            )

    def _has_data(self, period: tuple[date, date], data: DatasetContext) -> bool:
        try:
            resolved = resolve_date_range(
                DateRange(start=period[0], end=period[1]),
                data,
                anchor="today",
                time_zone=self._loaded.business.time_zone,
                now=self._now,
            )
        except ParameterError:
            return False
        return not resolved.empty

    def _noted(self, params: BaseModel, ranges: list[tuple[date, date] | None]) -> BaseModel:
        """The parameters, with the app's note for each period that starts before the data."""
        coverage = data_coverage(self._loaded)
        if coverage is not None:
            periods = [(r, unit_of(r)) for r in ranges if r is not None]
            for note in starts_notes(periods, coverage[0], self._loaded.business.locale):
                if note not in self.notes:
                    self.notes.append(note)
        return params

    def _calendar_period(
        self, date_range: DateRange | None, data: DatasetContext
    ) -> tuple[date, date] | None:
        """The calendar dates a routed range names (before clipping); None for no range."""
        if date_range is None:
            return None
        try:
            resolved = resolve_date_range(
                date_range,
                data,
                anchor="today",
                time_zone=self._loaded.business.time_zone,
                now=self._now,
            )
        except ParameterError:
            return None  # no usable date column: the tool reports it
        return resolved.period_start, resolved.period_end

    @property
    def _now(self) -> datetime:
        assert self.now is not None  # noqa: S101 - read at the start of run
        return self.now

    @property
    def _today(self) -> date:
        zone, _ = resolve_time_zone(self._loaded.business.time_zone)
        return self._now.astimezone(zone).date()

    def _unusable(self, exc: InvalidParametersError, name: str) -> _Routed:
        """Arguments still unusable after the retry. For a literal word whose period the
        retry still missed: the app's reply when its real dates have no data (the refusal
        for a comparison); otherwise a rephrase."""
        literal = self.literal
        if not isinstance(exc, LiteralPeriodError) or literal is None:
            return _Routed("invalid", name=name)
        if not literal.outside(exc.kind):
            return _Routed("invalid", name=name)
        if exc.comparison:
            outside = PeriodOutsideDataError(
                [literal.real[exc.kind]], literal.data_start, literal.data_end
            )
            return _Routed("outside", name=name, outside=outside)
        return _Routed("literal", name=name, literal=exc.kind)

    @property
    def _question(self) -> str:
        """The question routing answers: the original one when a button was clicked."""
        return self.continuation.question if self.continuation else self.req.content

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

    def _answer(self, routed: _Routed) -> Answer:
        locale = self._loaded.business.locale
        if routed.kind == "refusal":
            return declined(locale)
        if routed.kind in ("outside", "literal", "blank", "stale", "relative"):
            return self._no_data(routed)
        if routed.kind == "invalid":
            return clarify(fallback_text("rephrase", locale))
        if routed.kind == "text":
            return self._checked_clarification(
                sanitize_text(routed.text, max_chars=CONTROL_TEXT), [], NO_TOOL
            )
        if routed.kind == "control":
            return self._control(routed)
        assert routed.result is not None  # noqa: S101 - kind "result" always has one
        return self._explained(routed.result)

    def _no_data(self, routed: _Routed) -> Answer:
        """The app's own reply, with no figure: a period wholly outside the data (TD-057),
        a literal word whose real dates have no data (buttons, literal_days), a filter on
        the blank group's label, which no row could match (TD-078), or a holiday column
        built for another place than the business profile's (refresh it in Enrich)."""
        locale = self._loaded.business.locale
        if routed.kind == "relative":
            assert routed.reply is not None  # noqa: S101 - kind "relative" always has one
            reply = routed.reply
            if reply.button is not None:
                return clarify(reply.text, locale, [reply.button])
            return Answer(
                "unsupported",
                "unsupported",
                unsupported=Unsupported(
                    reason=reply.text,
                    suggested_alternative=fallback_text("outside.alternative", locale),
                ),
            )
        if routed.kind == "stale":
            assert routed.stale is not None  # noqa: S101 - kind "stale" always has one
            reason, alternative = stale_text(routed.stale, locale)
            return Answer(
                "unsupported",
                "unsupported",
                unsupported=Unsupported(reason=reason, suggested_alternative=alternative),
            )
        if routed.kind == "blank":
            reason, alternative = blank_filter_text(routed.text, locale)
            return Answer(
                "unsupported",
                "unsupported",
                unsupported=Unsupported(reason=reason, suggested_alternative=alternative),
            )
        if routed.kind == "literal":
            literal = self.literal
            assert literal is not None  # noqa: S101 - kind "literal" comes with literal words
            kind = next(k for k in literal.real if k == routed.literal)
            question, options = literal_day_text(
                kind, literal.real[kind], literal.data_start, literal.data_end, locale
            )
            return clarify(question, locale, options)
        assert routed.outside is not None  # noqa: S101 - kind "outside" always has one
        error = routed.outside
        reason, alternative = outside_data_text(
            error.periods, error.data_start, error.data_end, locale
        )
        return Answer(
            "unsupported",
            "unsupported",
            unsupported=Unsupported(reason=reason, suggested_alternative=alternative),
        )

    def _control(self, routed: _Routed) -> Answer:
        if routed.name == ASK_CLARIFICATION:
            assert isinstance(routed.params, AskClarificationParams)  # noqa: S101
            options = sanitize_list(
                list(routed.params.options), max_items=MAX_OPTIONS, max_chars=LABEL_TEXT
            )
            question = sanitize_text(routed.params.question, max_chars=CONTROL_TEXT)
            return self._checked_clarification(question, [o for o in options if o], routed.name)
        assert isinstance(routed.params, ReportUnsupportedParams)  # noqa: S101
        missing = sanitize_list(
            list(routed.params.missing_fields), max_items=MAX_MISSING_FIELDS, max_chars=LABEL_TEXT
        )
        return self._checked_refusal(
            sanitize_text(routed.params.reason, max_chars=CONTROL_TEXT),
            [f for f in missing if f],
            sanitize_text(routed.params.suggested_alternative, max_chars=CONTROL_TEXT),
            routed.name or NO_TOOL,
        )

    # ----- control text (TD-064) -----

    def _control_facts(self) -> ControlFacts:
        assert self.routing is not None  # noqa: S101 - control text follows routing
        return routing_facts(self.routing, data_coverage(self._loaded))

    def _checked_clarification(self, question: str, options: list[str], tool: str) -> Answer:
        """The model's clarification, its numbers grounded in what routing was shown.

        An option that fails is dropped; the question and the remaining options are kept
        while the question passes and at least 2 options remain (or none were offered).
        Otherwise the app's own rephrase text answers, with no options. A question that
        sanitises to nothing is the rephrase text, with the options that pass (as before)."""
        locale = self._loaded.business.locale
        if imitates_reply(question) or imitates_literal_reply(question):
            # Only the app writes the relative and literal-day replies and their buttons
            # (security review L1; step 7.4 B-L1).
            logger.warning(
                "control text imitates the app's reply", extra={"fields": {"tool": tool}}
            )
            return clarify("", locale)
        try:
            checked = check_clarification(question, options, self._control_facts())
        except Exception:
            logger.exception("control text check failed", extra={"fields": {"tool": tool}})
            return clarify("", locale)
        if not checked.problems:
            return clarify(question, locale, options)
        _log_control(tool, checked.problems, checked.dropped, checked.templated)
        return clarify("", locale) if checked.templated else clarify(question, locale, checked.kept)

    def _checked_refusal(
        self, reason: str, missing: list[str], suggestion: str, tool: str
    ) -> Answer:
        """The model's refusal, checked as one: any ungrounded number gives the app's own
        decline text, with no missing fields."""
        locale = self._loaded.business.locale
        template = declined(locale)
        try:
            problems = refusal_problems(reason, missing, suggestion, self._control_facts())
        except Exception:
            logger.exception("control text check failed", extra={"fields": {"tool": tool}})
            return template
        if problems:
            _log_control(tool, problems, 0, True)
            return template
        return Answer(
            "unsupported",
            "unsupported",
            unsupported=Unsupported(
                reason=reason or fallback_text("decline", locale),
                missing_fields=missing,
                suggested_alternative=suggestion,
            ),
        )

    def _explained(self, result: ToolResult) -> Answer:
        loaded = self._loaded
        types = {c.column_name: c.inferred_type for c in loaded.columns}
        presented = present(
            result,
            loaded.business.locale,
            loaded.business.currency,
            types,
            derivations_of(loaded.columns),
        )
        self.progress("explaining")
        explained = explain_result(
            self.deps.client,
            self._question,
            presented,
            deadline=self.job.deadline,
            on_check=lambda: self.progress("checking"),
            chosen=self.continuation or self.earlier,
        )
        if self.notes:
            explained = dataclasses.replace(
                explained, answer=with_notes(explained.answer, self.notes)
            )
        self.explanation = explained
        self.tally.calls.extend(explained.calls)
        source = explained.answer.explanation_source
        self.tally.explanation_source = source
        grounding_failed = any(f.startswith("grounding") for f in explained.failures)
        self.tally.grounding_passed = source == "ai" or (False if grounding_failed else None)
        return Answer(
            "answer",
            "success",
            answer=explained.answer,
            result=presented,
            stored_result=stored_result(result),
        )

    # ----- saving -----

    def _save(self, answer: Answer) -> Outcome:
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
        self, answer: Answer, run_id: UUID, answer_id: UUID
    ) -> tuple[str, dict[str, Any]]:
        result, total = capped_table(answer.result)
        result, truncated = capped_data(result)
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
        return plain_text(answer), response.model_dump(mode="json")

    def _run(self, status: RunStatus, answer: Answer | None = None) -> NewAnalysisRun:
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
        refund = refundable(error, billed=_billed(self.tally.calls))
        try:
            self.deps.store.fail(self.req, self.job.claim, run, refund=refund)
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
        if self.continuation is None:
            self.literal = literal_periods(self.req.content, loaded, self._now)
        dates = QuestionDates(self._now, self.literal, self.continuation, self.earlier)
        return build_routing_input(self._question, loaded, turns, profile, dates)


# ----- helpers -----


def _log_control(tool: str, problems: Sequence[Problem], dropped: int, templated: bool) -> None:
    """A handled degradation: problem kinds and counts only, never the text (it quotes it)."""
    logger.warning(
        "control text not grounded",
        extra={
            "fields": {
                "tool": tool,
                "kinds": sorted({p.kind for p in problems}),
                "options_dropped": dropped,
                "templated": templated,
            }
        },
    )


def _billed(calls: Sequence[LlmUsage]) -> bool:
    """Whether any Claude call of this question was billed (TD-066). Only calls that returned
    are in the tally: a busy, overloaded or timed-out call adds nothing."""
    return any(
        c.input_tokens
        or c.output_tokens
        or c.cache_read_tokens
        or c.cache_write_tokens
        or (c.est_cost_usd or 0) > 0
        for c in calls
    )


def _date_ranges(params: BaseModel) -> list[DateRange | None]:
    """The routed periods: period_a and period_b of a comparison, else the date range (None
    when it was left out); [] for a tool that takes no period."""
    if hasattr(params, "period_a") and hasattr(params, "period_b"):
        return [params.period_a, params.period_b]
    return [params.date_range] if hasattr(params, "date_range") else []


def _chose(ranges: Sequence[tuple[date, date] | None], chosen: Sequence[tuple[date, date]]) -> bool:
    """Whether the routed periods are the chosen ones: one chosen period among the routed
    ones; two chosen periods as period_a and period_b, in that order."""
    if len(chosen) == 1:
        return chosen[0] in ranges
    return list(ranges) == list(chosen)


def _dates(periods: Sequence[tuple[date, date]]) -> str:
    return " and ".join(f"start {a.isoformat()} and end {b.isoformat()}" for a, b in periods)


def _chosen_message(clicked: Continuation) -> str:
    """The tool error that sends the routing back once with the chosen dates (no data)."""
    periods = clicked.periods
    if len(periods) == 1:
        return f"Invalid parameters: use chosen_period as the date range, {_dates(periods)}."
    return (
        "Invalid parameters: use chosen_period as the two periods: period_a "
        f"{_dates(periods[:1])}, period_b {_dates(periods[1:])}."
    )


def _earlier_message(clicked: Continuation) -> str:
    """The retry after a click: the clicked dates for a follow-up, none for a new question."""
    periods = clicked.periods
    which = "those dates" if len(periods) == 1 else "those periods (either one for one date range)"
    return (
        "Invalid parameters: the question names no period. If it follows up the earlier "
        f"answer, use earlier_chosen_period, {_dates(periods)}: {which}. If it is a new "
        "question, use no date range (all the data)."
    )


def _with_periods(params: BaseModel, periods: Sequence[tuple[date, date]]) -> BaseModel:
    """The parameters with the given periods as explicit dates."""
    ranges = [DateRange(start=start, end=end) for start, end in periods]
    if hasattr(params, "period_a") and hasattr(params, "period_b") and len(ranges) == 2:
        return params.model_copy(update={"period_a": ranges[0], "period_b": ranges[1]})
    return params.model_copy(update={"date_range": ranges[0]})


def _values(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else [value]


__all__ = ["Deps", "LlmBusyError", "Outcome", "QuestionJob", "answer_question"]
