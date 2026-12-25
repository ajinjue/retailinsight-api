"""The answers a question can end with, before they are saved (app/ai/orchestrator.py): the
clarification, the app's own decline, the plain text kept with the message, and the capped
display table and data lists of the saved response."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from app.db.repositories.analysis_runs import RunStatus
from app.presentation.answer import StructuredAnswer
from app.presentation.templates import fallback_text
from app.schemas.analysis import PresentedResult
from app.schemas.conversations import TABLE_ROWS, Clarification, Unsupported


@dataclass(frozen=True)
class Answer:
    """What the question produced, before it is saved."""

    kind: Literal["answer", "clarification", "unsupported"]
    status: RunStatus
    answer: StructuredAnswer | None = None
    clarification: Clarification | None = None
    unsupported: Unsupported | None = None
    result: PresentedResult | None = None
    stored_result: dict[str, Any] | None = None


def clarify(question: str, locale: str = "en-CA", options: list[str] | None = None) -> Answer:
    if not question:
        question = fallback_text("rephrase", locale)
    return Answer(
        "clarification",
        "clarification",
        clarification=Clarification(question=question, options=[o for o in options or [] if o]),
    )


def declined(locale: str) -> Answer:
    """The app's own decline text (a refusal, or a refusal whose text is not grounded)."""
    return Answer(
        "unsupported",
        "unsupported",
        unsupported=Unsupported(
            reason=fallback_text("decline", locale),
            suggested_alternative=fallback_text("decline.alternative", locale),
        ),
    )


def plain_text(answer: Answer) -> str:
    if answer.answer is not None:
        return answer.answer.plain_text()
    if answer.clarification is not None:
        return "\n".join([answer.clarification.question, *answer.clarification.options])
    assert answer.unsupported is not None  # noqa: S101 - one of the three is always set
    u = answer.unsupported
    return "\n".join(
        p for p in (u.reason, ", ".join(u.missing_fields), u.suggested_alternative) if p
    )


def capped_table(result: PresentedResult | None) -> tuple[PresentedResult | None, int | None]:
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


def chart_lists(result: PresentedResult) -> set[str]:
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


def capped_data(result: PresentedResult | None) -> tuple[PresentedResult | None, list[str]]:
    """The result with its long data lists cut to TABLE_ROWS items, as stored runs keep them.

    The lists a chart is drawn from stay whole. Returns the names of the shortened lists.
    """
    if result is None or not isinstance(result.data, dict):
        return result, []
    whole = chart_lists(result)
    long = sorted(
        name
        for name, value in result.data.items()
        if isinstance(value, list) and len(value) > TABLE_ROWS and name not in whole
    )
    if not long:
        return result, []
    data = {k: v[:TABLE_ROWS] if k in long else v for k, v in result.data.items()}
    return result.model_copy(update={"data": data}), long
