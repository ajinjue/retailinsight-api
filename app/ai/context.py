"""What Claude sees per request (PRD 9.4, 10.6): bounded, escaped, described as data.

The system prompt and tools are fixed and come first (cached); everything here goes into the
user message after them. All text that comes from users or their files (the question, the
business profile, column names, descriptions, sample values, earlier turns, result values) is
untrusted:

- it is truncated (TD-015: business-profile list items at 80 characters, and the caps below),
- control and format characters are removed,
- it is written as JSON inside a data tag, with "<", ">" and "&" escaped as \\u003c, \\u003e
  and \\u0026, so no value can close the tag or open another one,
- and the system prompts say the tags hold data, not instructions.

Column names are never shortened: tools must match them exactly (upload caps them at 100
characters). Only metadata, a few short sample values and at most 50 result rows are sent;
never the dataset itself.

explanation_payload() is also what the grounding check compares the answer with, so the
model is checked against exactly the display strings it was shown.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

from app.analytics.contract import ToolWarning
from app.presentation.format import (
    format_count,
    format_date,
    format_period,
    format_period_label,
    hidden_values,
)
from app.presentation.ranking import ranking_payload
from app.presentation.sanitize import is_hidden
from app.schemas.analysis import PresentedResult
from app.schemas.conversations import QUESTION_CHARS as QUESTION  # one limit: API and prompt
from app.schemas.datasets import DatasetColumn

logger = logging.getLogger(__name__)

PROMPTS = Path(__file__).resolve().parent / "prompts"

LLM_RESULT_ROWS = 50  # PRD 10.4: result tables sent to the LLM
PROFILE_TEXT = 120  # business name, type, industry, country, region
PROFILE_ITEM = 80  # each sales channel and product category (TD-015)
PROFILE_ITEMS = 30
GOALS = 300
DESCRIPTION = 200
SAMPLE_VALUES = 3
SAMPLE_TEXT = 40
TURNS = 6  # completed turns sent as follow-up context (PRD 9.4); also read by questions.store
TURN_TEXT = 500
LAST_RESULT_TEXT = 500
RESULT_TEXT = 200  # a category or other text value inside the result
MAX_CONTEXT_CHARS = 24_000  # the routing context as a whole; samples go first, then the rest

_RUNS_OF_SPACES = re.compile(" {2,}")
# Line and paragraph breaks of any kind become spaces, so words (and digits) never join.
_BREAKS = frozenset("\n\r\t\x0b\x0c\x85\u2028\u2029")
_ESCAPES = {"<": "\\u003c", ">": "\\u003e", "&": "\\u0026"}


def load_prompt(name: str) -> str:
    """A prompt file as UTF-8 text with LF line endings (the same bytes on every OS)."""
    text = (PROMPTS / name).read_text(encoding="utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def clean(value: Any, limit: int) -> str:
    """Untrusted text: visible characters only (newlines become spaces), at most limit."""
    visible = _RUNS_OF_SPACES.sub(" ", visible_text(value)).strip()  # no-break spaces kept
    return visible if len(visible) <= limit else visible[: limit - 1].rstrip() + "…"


def visible_text(value: Any) -> str:
    """value without hidden characters (sanitize.is_hidden); breaks become spaces.

    Column names are not passed through this: tools must match the stored name exactly, so
    they are sent as stored (escaped by data_tag). Upload removes control and format
    characters from headers; other invisible ones are TD-045."""
    return "".join(
        " " if ch in _BREAKS else ch for ch in str(value) if ch in _BREAKS or not is_hidden(ch)
    )


def data_tag(name: str, payload: Any) -> str:
    """payload as escaped JSON inside <name>…</name>; no value can close or open a tag."""
    text = json.dumps(payload, ensure_ascii=False, indent=None, separators=(",", ":"))
    for char, escape in _ESCAPES.items():
        text = text.replace(char, escape)
    text = text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return f"<{name}>{text}</{name}>"


# ----- routing context -----


@dataclass(frozen=True)
class BusinessProfile:
    """The owner's business profile (public.business_profiles); every field is untrusted."""

    business_name: str | None = None
    business_type: str | None = None
    industry: str | None = None
    sales_channels: Sequence[str] = ()
    country: str | None = None
    region: str | None = None
    currency: str = "CAD"
    locale: str = "en-CA"
    time_zone: str = "America/Toronto"
    product_categories: Sequence[str] = ()
    goals: str | None = None


@dataclass(frozen=True)
class Turn:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class RoutingInput:
    question: str
    business: BusinessProfile
    dataset_name: str
    row_count: int
    columns: Sequence[DatasetColumn]
    # Relative periods are the real calendar (owner decision 2026-12-28): today's date in the
    # business time zone, and the first and last dates in the data (None without dates).
    today: date
    data_covers: tuple[date, date] | None = None
    samples: Mapping[str, Sequence[Any]] = field(default_factory=dict)
    turns: Sequence[Turn] = ()  # oldest first; only the last TURNS are sent
    last_result: str | None = None  # a short summary of the previous answer
    # Comparison periods the app computed (app/analytics/periods.py); None without dates.
    periods: Mapping[str, str] | None = None
    # The real dates of "today", "yesterday" and "this week" when the question uses one of
    # those words (app/ai/literal_days.py), and the dates a clicked button chose in place of
    # one (with the word they replace).
    calendar_days: Mapping[str, str] | None = None
    chosen_period: Mapping[str, str] | None = None
    # The dates a button clicked in an earlier turn chose: a follow-up naming no new period
    # keeps them (app/ai/relative_periods.py).
    earlier_chosen_period: Mapping[str, str] | None = None


def _profile(business: BusinessProfile) -> dict[str, Any]:
    def text(value: str | None, limit: int = PROFILE_TEXT) -> str | None:
        return clean(value, limit) if value else None

    def items(values: Sequence[str]) -> list[str]:
        return [clean(v, PROFILE_ITEM) for v in list(values)[:PROFILE_ITEMS] if str(v).strip()]

    return {
        "business_name": text(business.business_name),
        "business_type": text(business.business_type),
        "industry": text(business.industry),
        "sales_channels": items(business.sales_channels),
        "product_categories": items(business.product_categories),
        "country": text(business.country),
        "region": text(business.region),
        "currency": clean(business.currency, 3),
        "goals": text(business.goals, GOALS),
    }


def _role(column: DatasetColumn) -> tuple[str | None, str]:
    if column.confirmed_role is not None:
        return column.confirmed_role, "confirmed"
    if column.needs_confirmation:
        return column.suggested_role, "suggested, needs confirmation"
    return column.suggested_role, "suggested"


def _column(
    column: DatasetColumn, samples: Sequence[Any], *, with_samples: bool, with_description: bool
) -> dict[str, Any]:
    role, status = _role(column)
    out: dict[str, Any] = {
        "name": column.column_name,  # exact: tools must match it (escaped by data_tag)
        "type": column.inferred_type,
        "role": role,
        "role_status": status,
    }
    if with_description and column.description:
        out["description"] = clean(column.description, DESCRIPTION)
    if with_description and column.unit:
        out["unit"] = clean(column.unit, 40)
    if with_samples and samples:
        out["samples"] = [clean(v, SAMPLE_TEXT) for v in list(samples)[:SAMPLE_VALUES]]
    return out


def _dataset(inp: RoutingInput, *, with_samples: bool, with_description: bool) -> dict[str, Any]:
    return {
        "name": clean(inp.dataset_name, PROFILE_TEXT),
        "rows": inp.row_count,
        "today": inp.today.isoformat(),
        "data_covers": (
            f"{inp.data_covers[0].isoformat()}..{inp.data_covers[1].isoformat()}"
            if inp.data_covers
            else None
        ),
        **({"periods": dict(inp.periods)} if inp.periods else {}),
        **({"calendar_days": dict(inp.calendar_days)} if inp.calendar_days else {}),
        **({"chosen_period": dict(inp.chosen_period)} if inp.chosen_period else {}),
        **(
            {"earlier_chosen_period": dict(inp.earlier_chosen_period)}
            if inp.earlier_chosen_period
            else {}
        ),
        "columns": [
            _column(
                c,
                inp.samples.get(c.column_name, ()),
                with_samples=with_samples,
                with_description=with_description,
            )
            for c in sorted(inp.columns, key=lambda c: c.position)
        ],
    }


def _conversation(inp: RoutingInput, turns: int) -> dict[str, Any]:
    recent = list(inp.turns)[-turns:] if turns else []
    return {
        "recent_turns": [{"role": t.role, "text": clean(t.text, TURN_TEXT)} for t in recent],
        "last_result": clean(inp.last_result, LAST_RESULT_TEXT) if inp.last_result else None,
    }


def routing_context(inp: RoutingInput) -> str:
    """The user message of the routing call, within MAX_CONTEXT_CHARS.

    If it is too long, sample values are dropped first, then descriptions, then older turns;
    column names, types and roles are always kept.
    """
    attempts = (
        (True, True, TURNS),
        (False, True, TURNS),
        (False, False, TURNS),
        (False, False, 2),
        (False, False, 0),
    )
    text = ""
    for with_samples, with_description, turns in attempts:
        text = "\n".join(
            (
                data_tag("business_profile", _profile(inp.business)),
                data_tag(
                    "dataset",
                    _dataset(inp, with_samples=with_samples, with_description=with_description),
                ),
                data_tag("conversation", _conversation(inp, turns)),
                data_tag("question", clean(inp.question, QUESTION)),
            )
        )
        if len(text) <= MAX_CONTEXT_CHARS:
            return text
    # Still over the cap with only names, types and roles left (escaping makes "<" six
    # characters): sent anyway, since the columns are needed, and logged (size only).
    logger.warning("routing context over its cap", extra={"fields": {"chars": len(text)}})
    return text


# ----- explanation context -----


def _warning(warning: ToolWarning, locale: str) -> dict[str, Any]:
    out: dict[str, Any] = {"code": warning.code}
    if warning.column is not None:
        out["column"] = clean(warning.column, RESULT_TEXT)
    if warning.count is not None:
        out["count"] = format_count(warning.count, locale)
    if warning.start is not None and warning.end is not None:
        out["period"] = format_period(warning.start, warning.end, locale)
    if warning.included is not None:  # undated_rows: in the result, or left out
        out["included"] = warning.included
    if warning.reasons:  # derived_blank: rows left out, by input column or reason
        out["reasons"] = {
            clean(readable_name(k), RESULT_TEXT): format_count(v, locale)
            for k, v in warning.reasons.items()
        }
    return out


# Grouping keys whose value is a column name (shown readable to the explanation call).
COLUMN_KEYS = frozenset({"dimension", "x", "y", "date_column"})
# outlier_check focus: rows of each side, never the combined count (owner review, 2026-12-17).
FOCUS_ROWS = frozenset({"focus.rows_used", "baseline.rows_used"})


def readable_name(column: str) -> str:
    """A column name as words for the explanation call ("sales_amount" -> "sales amount");
    the API result and the routing call keep the raw name, and grounding accepts both."""
    return re.sub(r"[\s_]+", " ", column).strip() or column


def _rows_used(result: PresentedResult) -> dict[str, str]:
    """The rows behind the result; for an outlier_check focus, each side's own count."""
    locale = result.display.locale
    data = result.data if isinstance(result.data, Mapping) else {}
    focus, baseline = data.get("focus"), data.get("baseline")
    if isinstance(focus, Mapping) and isinstance(baseline, Mapping):
        asked, history = focus.get("rows_used"), baseline.get("rows_used")
        if isinstance(asked, int) and isinstance(history, int):
            return {
                "rows_used_asked_period": format_count(asked, locale),
                "rows_used_comparison_period": format_count(history, locale),
            }
    return {"rows_used": format_count(result.row_count_used, locale)}


def _filters(result: PresentedResult) -> list[dict[str, Any]]:
    def shown(value: Any) -> Any:
        if isinstance(value, list):
            return [shown(v) for v in value]
        return clean(value, RESULT_TEXT) if isinstance(value, str) else value

    return [
        {"column": clean(readable_name(f.column), RESULT_TEXT), "op": f.op, "value": shown(f.value)}
        for f in result.filters
    ]


def explanation_payload(result: PresentedResult) -> dict[str, Any]:
    """What the explanation call is shown, and what grounding checks the answer against."""
    display = result.display
    locale = display.locale
    labels = _period_labels(result)  # "Dec 1, 2025" -> "December 2025" for a monthly series
    table = None
    if display.table is not None:
        rows = display.table.rows
        table = {
            "columns": display.table.columns,
            "rows": [
                [clean(labels.get(cell, cell), RESULT_TEXT) for cell in row]
                for row in rows[:LLM_RESULT_ROWS]
            ],
            "rows_shown": format_count(min(len(rows), LLM_RESULT_ROWS), locale),
            "rows_in_result": format_count(len(rows), locale),
        }
    grouping = result.grouping or {}
    return {
        "tool": result.tool_name,
        "status": result.status,
        "metric": (
            {"column": readable_name(result.metric.column), "agg": result.metric.agg}
            if result.metric
            else None
        ),
        "filters": _filters(result),
        "grouping": {
            k: _grouping_value(k, v, locale)
            for k, v in grouping.items()
            if not isinstance(v, dict | list)
        },
        "period": display.date_range,
        "anchor_date": format_date(result.anchor_date, locale) if result.anchor_date else None,
        **_rows_used(result),
        "values": {
            k: clean(labels.get(v, v) if k.endswith("period") else v, RESULT_TEXT)
            for k, v in display.values.items()
            if k not in hidden_values(result.tool_name, result.data) and k not in FOCUS_ROWS
        },
        "table": table,
        "warnings": [_warning(w, locale) for w in result.warnings],
        **({"comparison_period": comparison} if (comparison := comparison_period(result)) else {}),
        # The highest and lowest groups and each group's rank, computed (so the explanation
        # never has to work out an order from a table listed in calendar order).
        **({"ranking": ranking} if (ranking := _ranking(result)) else {}),
        # How the Enrich columns used were built (only when the result used one).
        **(
            {"derived_columns": [clean(n, RESULT_TEXT) for n in display.derived_notes]}
            if display.derived_notes
            else {}
        ),
    }


def _period_labels(result: PresentedResult) -> dict[str, str]:
    """A time series by month, quarter or year: each period's displayed first day ("Dec 1,
    2025") -> its name ("December 2025"), so the explanation never calls a whole month by its
    first day. Display strings for users are unchanged."""
    grain = (result.grouping or {}).get("grain")
    data = result.data if isinstance(result.data, Mapping) else {}
    if grain not in ("month", "quarter", "year") or not isinstance(data, Mapping):
        return {}
    locale = result.display.locale
    starts = [r.get("period_start") for r in data.get("rows") or () if isinstance(r, Mapping)]
    summary = data.get("summary")
    if isinstance(summary, Mapping):
        starts += [summary.get("min_period"), summary.get("max_period")]
    labels: dict[str, str] = {}
    for start in starts:
        if isinstance(start, str) and start:
            label = format_period_label(start, str(grain), locale)
            if label is not None:
                labels[format_date(start, locale)] = label
    return labels


def _ranking(result: PresentedResult) -> dict[str, Any] | None:
    found = ranking_payload(result)
    if found is None:
        return None
    return {
        **found,
        "highest": [clean(g, RESULT_TEXT) for g in found["highest"]],
        **(
            {"lowest": [clean(g, RESULT_TEXT) for g in found["lowest"]]}
            if "lowest" in found
            else {}
        ),
        "ranks": [
            {
                "group": clean(r["group"], RESULT_TEXT),
                "rank": format_count(r["rank"], result.display.locale),
            }
            for r in found["ranks"]
        ],
    }


def _grouping_value(key: str, value: Any, locale: str) -> Any:
    if isinstance(value, int) and not isinstance(value, bool):
        return format_count(value, locale)
    if key in COLUMN_KEYS and isinstance(value, str):
        return readable_name(value)
    return value


def comparison_period(result: PresentedResult) -> str | None:
    """outlier_check focus: the history the asked period was compared with, as one period
    ("Nov 2–29, 2026"), for the answer to copy (app/ai/verdict.py checks it is named)."""
    data = result.data if isinstance(result.data, Mapping) else {}
    baseline = data.get("baseline") if result.tool_name == "outlier_check" else None
    if not isinstance(baseline, Mapping) or not baseline.get("start") or not baseline.get("end"):
        return None
    return format_period(baseline["start"], baseline["end"], result.display.locale)


def explanation_context(
    question: str, result: PresentedResult, chosen: Mapping[str, str] | None = None
) -> str:
    """The user message of the explanation call. chosen: the dates a clicked button chose in
    place of a word such as "today" (app/ai/literal_days.py), never to be called by it."""
    parts = [data_tag("question", clean(question, QUESTION))]
    if chosen:
        parts.append(data_tag("chosen_period", dict(chosen)))
    parts.append(data_tag("result", explanation_payload(result)))
    return "\n".join(parts)
