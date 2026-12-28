"""The explanation step (PRD 10.6 steps 8-10, FR-38): a checked answer or the template.

One call with structured outputs (headline, details, caveats); the draft is parsed, every
field sanitised (so what is checked is what users see), the limits checked and every number
grounded. A draft that fails any of these, a cut-off reply or a refusal is regenerated once;
if the second attempt fails too, the templated answer is used (explanation_source =
"template", a handled degradation logged as a WARNING).

The regeneration is told why the first draft was rejected (prompts/explanation_retry.md): the
failure kind and, for grounding, the rejected words or numbers, at most REJECTED_ITEMS of at
most REJECTED_CHARS each, inside a <rejected_draft> data tag (escaped like every other data
tag). The draft itself is never sent back.

Each question's deadline (TD-041) bounds both attempts; when too little time is left, the
template answers without another call.

If Claude is busy or unavailable at this point, or a check itself raises an unexpected error
(failure kind "check_error", logged with its traceback and never the draft; no
regeneration), the numbers are already computed, so the
templated answer is returned rather than an error (also logged as a WARNING); the caller
still learns which attempts failed and why from Explanation.failures, and each checked draft
from Explanation.drafts (telemetry for the evaluation, TD-053). The log holds the kinds
of failure and, per attempt, the rejected words that come from grounding's fixed number- and
quantity-word lists (grounding.loggable_words); the AI text, the question, labels and values
are never logged.

An outlier_check focus whose asked period has rows but no value of the metric (focus.reason
no_values) is answered by the app's own template with no call (fix/rows-used-blank-measures):
the answer must say the value is not available, never that the period was not unusual or had
no rows.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from pydantic import ValidationError

from app.ai.calendar_check import CALENDAR, CALENDAR_DETAIL, calendar_problems
from app.ai.client import ClaudeClient, LlmUsage
from app.ai.compare_check import HEADLINE_ORDER, HEADLINE_ORDER_DETAIL, headline_problems
from app.ai.context import clean, data_tag, explanation_context, load_prompt
from app.ai.deadline import Deadline
from app.ai.grounding import Problem, check_grounding, loggable_words
from app.ai.literal_days import Continuation, data_names, mentions
from app.ai.rank_check import RANKING, RANKING_DETAIL, ranking_problems
from app.ai.relative_periods import mentions_relative
from app.ai.verdict import verdict_problems
from app.ai.whole_data import WHOLE_DATA, WHOLE_DATA_DETAIL, whole_data_problems
from app.errors import LlmBusyError, LlmUnavailableError
from app.observability import note_request
from app.presentation.answer import (
    HEADLINE_CHARS,
    ITEM_CHARS,
    MAX_CAVEATS,
    MAX_DETAILS,
    ExplanationDraft,
    StructuredAnswer,
    draft_schema,
)
from app.presentation.sanitize import INPUT_FACTOR, sanitize_list, sanitize_text
from app.presentation.templates import templated_answer, with_app_caveats
from app.schemas.analysis import PresentedResult

logger = logging.getLogger(__name__)

ATTEMPTS = 2  # the first answer and one regeneration
MIN_EXPLAIN_S = 8.0  # time an explanation attempt needs; less left -> the template
SYSTEM_PROMPT = "explanation_system.md"
RETRY_PROMPT = "explanation_retry.md"
REJECTED_ITEMS = 5  # rejected words or numbers sent back to the regeneration
REJECTED_CHARS = 40
CHECK_ERROR = "check_error"  # a check raised: the template answers at once


def app_answers(result: PresentedResult) -> bool:
    """Whether the app answers alone: an outlier_check focus with rows but no values."""
    data = result.data if isinstance(result.data, Mapping) else {}
    focus = data.get("focus") if result.tool_name == "outlier_check" else None
    return isinstance(focus, Mapping) and focus.get("reason") == "no_values"


@dataclass(frozen=True)
class CheckedDraft:
    """One draft as checked: why it was rejected ("" when accepted) and its grounding problems.

    text is the reply as Claude wrote it. It is for the evaluation only (TD-053): it stays in
    memory and is never logged, saved or sent to a client; repr leaves it out, like the
    problems, which quote the draft. Never asdict, pickle or serialise it.
    """

    reason: str
    problems: tuple[Problem, ...] = field(default=(), repr=False)
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class Explanation:
    answer: StructuredAnswer
    calls: list[LlmUsage] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)  # one reason per failed attempt
    drafts: list[CheckedDraft] = field(default_factory=list)  # each checked draft, in order


@dataclass(frozen=True)
class _Checked:
    answer: StructuredAnswer | None
    reason: str = ""
    problems: tuple[Problem, ...] = ()  # grounding problems, when reason is grounding


def check_draft(
    text: str, result: PresentedResult, chosen: Continuation | None = None
) -> tuple[StructuredAnswer | None, str]:
    """The sanitised, limited and grounded answer in a draft, or why there is none."""
    checked = _check_draft(text, result, chosen)
    return checked.answer, checked.reason


def _check_draft(
    text: str, result: PresentedResult, chosen: Continuation | None = None
) -> _Checked:
    try:
        draft = ExplanationDraft.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError):
        return _Checked(None, "not_json")
    # Over-long lists are refused rather than cut: a cut list could drop the caveat that
    # explains a number in the details.
    if len(draft.details) > MAX_DETAILS or len(draft.caveats) > MAX_CAVEATS:
        return _Checked(None, "too_many_items")
    # Far over any limit: refused before any pattern runs on it.
    items = [*draft.details, *draft.caveats]
    if len(draft.headline) > HEADLINE_CHARS * INPUT_FACTOR or any(
        len(item) > ITEM_CHARS * INPUT_FACTOR for item in items
    ):
        return _Checked(None, "limits")
    try:
        answer = StructuredAnswer(
            headline=sanitize_text(draft.headline, max_chars=HEADLINE_CHARS),
            details=sanitize_list(draft.details, max_items=MAX_DETAILS, max_chars=ITEM_CHARS),
            caveats=sanitize_list(draft.caveats, max_items=MAX_CAVEATS, max_chars=ITEM_CHARS),
            explanation_source="ai",
        )
    except ValidationError:
        return _Checked(None, "limits")
    return _content_checks(answer, result, chosen)


def _content_checks(
    answer: StructuredAnswer, result: PresentedResult, chosen: Continuation | None
) -> _Checked:
    """Grounding, then the words the answer must not use for the period."""
    report = check_grounding(answer.texts(), result)
    if not report.ok:
        kinds = ",".join(sorted({p.kind for p in report.problems}))
        return _Checked(None, "grounding:" + kinds, report.problems)
    if chosen is not None:
        # The dates a button chose are never called by the word they replace ("today"), nor
        # by any relative period ("this month", "le mois dernier") for the relative reply's.
        names = data_names(result)
        if chosen.kind is not None and mentions(answer.texts(), chosen.kind, names):
            return _Checked(None, "replaced_word", (Problem("replaced_word", chosen.word),))
        said = mentions_relative(answer.texts(), names) if chosen.kind is None else None
        if said is not None:
            return _Checked(None, "replaced_word", (Problem("replaced_word", said),))
    # The deterministic content checks, in order: the outlier verdict, "the whole file" when
    # undated rows were left out, per day without a cause for calendar groups, the rank a
    # group is called by, and how a comparison states its change.
    checks: tuple[tuple[str, Callable[[], tuple[Problem, ...]]], ...] = (
        ("verdict", lambda: verdict_problems(answer, result)),
        (WHOLE_DATA, lambda: whole_data_problems(answer.texts(), result)),
        (CALENDAR, lambda: calendar_problems(answer, result)),
        (RANKING, lambda: ranking_problems(answer, result)),
        (HEADLINE_ORDER, lambda: headline_problems(answer, result)),
    )
    for reason, check in checks:
        problems = check()
        if problems:
            return _Checked(None, reason, problems)
    return _Checked(answer)


def retry_content(content: str, reason: str, problems: tuple[Problem, ...]) -> str:
    """The regeneration's user message: the same data, why the draft was rejected (as data)
    and the retry instructions."""
    rejected: list[str] = []
    for problem in problems:
        item = clean(problem.text, REJECTED_CHARS)
        if item and item not in rejected:
            rejected.append(item)
    feedback: dict[str, object] = {"reason": reason, "rejected": rejected[:REJECTED_ITEMS]}
    if reason == WHOLE_DATA:
        feedback["detail"] = WHOLE_DATA_DETAIL
    if reason == CALENDAR:
        feedback["detail"] = CALENDAR_DETAIL
    if reason == RANKING:
        feedback["detail"] = RANKING_DETAIL
    if reason == HEADLINE_ORDER:
        feedback["detail"] = HEADLINE_ORDER_DETAIL
    parts = (content, data_tag("rejected_draft", feedback), load_prompt(RETRY_PROMPT))
    return "\n".join(parts)


def _record_app_answer(result: PresentedResult) -> None:
    """A field of the request's one INFO line (TD-097); its own INFO line only outside a
    request (the evaluation) or once the request's line is written (a job whose client went
    away)."""
    if not note_request("app_answer", result.tool_name):
        logger.info("app answer", extra={"fields": {"tool": result.tool_name}})


def explain_result(
    client: ClaudeClient,
    question: str,
    result: PresentedResult,
    *,
    deadline: Deadline | None = None,
    on_check: Callable[[], None] | None = None,
    chosen: Continuation | None = None,
) -> Explanation:
    """A checked AI explanation of the result, or its templated answer.

    With a deadline, an attempt is started only while MIN_EXPLAIN_S is left; otherwise the
    template answers at once (failure kind "deadline"), since the numbers already exist.
    """
    if app_answers(result):
        _record_app_answer(result)
        return Explanation(templated_answer(result), [], [], [])
    system = load_prompt(SYSTEM_PROMPT)
    payload = chosen.payload(result.display.locale) if chosen is not None else None
    content = explanation_context(question, result, payload)
    calls: list[LlmUsage] = []
    failures: list[str] = []
    drafts: list[CheckedDraft] = []
    rejected_words: list[list[str]] = []  # per failed attempt; fixed-list words only
    message = content
    for _ in range(ATTEMPTS):
        if deadline is not None and deadline.remaining() < MIN_EXPLAIN_S:
            failures.append("deadline")
            break
        try:
            reply = client.create(
                system=system,
                messages=[{"role": "user", "content": message}],
                output_schema=draft_schema(),
                max_tokens=client.explain_max_tokens,
                deadline=deadline,
            )
        except (LlmBusyError, LlmUnavailableError) as exc:
            failures.append(exc.code)
            rejected_words.append([])
            break  # the client already retried; the template answers now
        calls.append(reply.usage)
        if on_check is not None:
            on_check()  # progress: the draft is being checked (stage "checking")
        if reply.kind != "ok":
            failures.append(reply.kind)
            rejected_words.append([])
            message = retry_content(content, reply.kind, ())
            continue
        text = reply.text()
        try:
            checked = _check_draft(text, result, chosen)
        except Exception:
            # A bug in a check (grounding, the verdict) must not fail an answer whose numbers
            # exist (TD-064 L1): the template answers, with no regeneration (the same check
            # would run again). The traceback is logged; the draft is not.
            logger.exception("draft check failed", extra={"fields": {"tool": result.tool_name}})
            drafts.append(CheckedDraft(CHECK_ERROR, (), text))
            failures.append(CHECK_ERROR)
            rejected_words.append([])
            break
        drafts.append(CheckedDraft(checked.reason, checked.problems, text))
        if checked.answer is not None:
            return Explanation(with_app_caveats(checked.answer, result), calls, failures, drafts)
        failures.append(checked.reason)
        rejected_words.append(loggable_words(checked.problems))
        message = retry_content(content, checked.reason, checked.problems)
    if len(rejected_words) < len(failures):  # the deadline stopped the loop
        rejected_words.append([])
    logger.warning(
        "templated answer used",
        extra={
            "fields": {
                "tool": result.tool_name,
                "failures": failures,
                "rejected_words": rejected_words,
            }
        },
    )
    return Explanation(templated_answer(result), calls, failures, drafts)
