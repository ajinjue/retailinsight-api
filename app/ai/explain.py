"""The explanation step (PRD 10.6 steps 8-10, FR-38): a checked answer or the template.

One call with structured outputs (headline, details, caveats); the draft is parsed, every
field sanitised (so what is checked is what users see), the limits checked and every number
grounded. A draft that fails any of these, a cut-off reply or a refusal is regenerated once;
if the second attempt fails too, the templated answer is used (explanation_source =
"template", a handled degradation logged as a WARNING).

Each question's deadline (TD-041) bounds both attempts; when too little time is left, the
template answers without another call.

If Claude is busy or unavailable at this point the numbers are already computed, so the
templated answer is returned rather than an error (also logged as a WARNING); the caller
still learns which attempts failed and why from Explanation.failures. Reasons are kinds of
failure only; the AI text and the question are never logged.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import ValidationError

from app.ai.client import ClaudeClient, LlmUsage
from app.ai.context import explanation_context, load_prompt
from app.ai.deadline import Deadline
from app.ai.grounding import check_grounding
from app.errors import LlmBusyError, LlmUnavailableError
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
from app.presentation.templates import templated_answer
from app.schemas.analysis import PresentedResult

logger = logging.getLogger(__name__)

ATTEMPTS = 2  # the first answer and one regeneration
MIN_EXPLAIN_S = 8.0  # time an explanation attempt needs; less left -> the template
SYSTEM_PROMPT = "explanation_system.md"


@dataclass(frozen=True)
class Explanation:
    answer: StructuredAnswer
    calls: list[LlmUsage] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)  # one reason per failed attempt


def check_draft(text: str, result: PresentedResult) -> tuple[StructuredAnswer | None, str]:
    """The sanitised, limited and grounded answer in a draft, or why there is none."""
    try:
        draft = ExplanationDraft.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError):
        return None, "not_json"
    # Over-long lists are refused rather than cut: a cut list could drop the caveat that
    # explains a number in the details.
    if len(draft.details) > MAX_DETAILS or len(draft.caveats) > MAX_CAVEATS:
        return None, "too_many_items"
    # Far over any limit: refused before any pattern runs on it.
    items = [*draft.details, *draft.caveats]
    if len(draft.headline) > HEADLINE_CHARS * INPUT_FACTOR or any(
        len(item) > ITEM_CHARS * INPUT_FACTOR for item in items
    ):
        return None, "limits"
    try:
        answer = StructuredAnswer(
            headline=sanitize_text(draft.headline, max_chars=HEADLINE_CHARS),
            details=sanitize_list(draft.details, max_items=MAX_DETAILS, max_chars=ITEM_CHARS),
            caveats=sanitize_list(draft.caveats, max_items=MAX_CAVEATS, max_chars=ITEM_CHARS),
            explanation_source="ai",
        )
    except ValidationError:
        return None, "limits"
    report = check_grounding(answer.texts(), result)
    if not report.ok:
        return None, "grounding:" + ",".join(sorted({p.kind for p in report.problems}))
    return answer, ""


def explain_result(
    client: ClaudeClient,
    question: str,
    result: PresentedResult,
    *,
    deadline: Deadline | None = None,
    on_check: Callable[[], None] | None = None,
) -> Explanation:
    """A checked AI explanation of the result, or its templated answer.

    With a deadline, an attempt is started only while MIN_EXPLAIN_S is left; otherwise the
    template answers at once (failure kind "deadline"), since the numbers already exist.
    """
    system = load_prompt(SYSTEM_PROMPT)
    content = explanation_context(question, result)
    calls: list[LlmUsage] = []
    failures: list[str] = []
    for _ in range(ATTEMPTS):
        if deadline is not None and deadline.remaining() < MIN_EXPLAIN_S:
            failures.append("deadline")
            break
        try:
            reply = client.create(
                system=system,
                messages=[{"role": "user", "content": content}],
                output_schema=draft_schema(),
                max_tokens=client.explain_max_tokens,
                deadline=deadline,
            )
        except (LlmBusyError, LlmUnavailableError) as exc:
            failures.append(exc.code)
            break  # the client already retried; the template answers now
        calls.append(reply.usage)
        if on_check is not None:
            on_check()  # progress: the draft is being checked (stage "checking")
        if reply.kind != "ok":
            failures.append(reply.kind)
            continue
        answer, reason = check_draft(reply.text(), result)
        if answer is not None:
            return Explanation(answer, calls, failures)
        failures.append(reason)
    logger.warning(
        "templated answer used",
        extra={"fields": {"tool": result.tool_name, "failures": failures}},
    )
    return Explanation(templated_answer(result), calls, failures)
