"""Live check of the AI building blocks: two real Claude API calls. Costs money (owner only).

Usage (the owner runs it; Claude Code never does):
    uv run python eval/check_ai_live.py --live
    uv run python eval/check_ai_live.py --live --find-level

It refuses to run unless --live is the first argument, before the Anthropic SDK is even
imported. With it, it reads the key and model from .env (app/config.py), loads the demo CSV
locally (no database, no Storage), and sends:
1. one routing call with the real system prompt and the 12 tool schemas (strict as
   STRICT_LEVEL in app/ai/tools.py says), for evaluation question S01, and runs the chosen
   tool on the demo data;
2. one explanation call with structured outputs (no regeneration).
It prints the tool call, the tokens and estimated cost of each call, and the checked answer
(sanitised, limits, grounding). Retries are off so nothing is paid twice; the timeout is
longer than in the app because the first call with new schemas compiles their grammar.

--find-level first tries the strictness levels A, B, C and D in order (TD-043), each with one
small call (max_tokens PROBE_MAX_TOKENS), and stops at the first level the API accepts. Only a
400 about grammar size or schema complexity moves on to the next level; any other error stops
the run. The two calls above then run at that level. It prints the level, its grammar_size
(the number tests/ai/test_tool_schemas.py checks), and the tokens and cost of every call.

An API error is printed as one line (status and Anthropic's message), never a traceback; the
script never reads the key itself, and anything shaped like a key is masked. Expected cost on
claude-opus-5-5: roughly US$0.03-0.10, plus a few cents per accepted probe.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
QUESTION_ID = "S01"
QUESTION = "What were total sales last month?"  # eval/questions.yaml, S01
FIRST_CALL_TIMEOUT_S = 240.0
FIND_LEVEL = "--find-level"
PROBE_MAX_TOKENS = 32
PROBE_MESSAGE = "Reply with the single word ready."
# A 400 that means the schemas are too big to compile (move on to the next level).
GRAMMAR_REFUSAL = re.compile(r"grammar|too complex|complexity", re.IGNORECASE)
_KEY_LIKE = re.compile(r"sk-ant-[A-Za-z0-9_\-]+")
_MESSAGE_CHARS = 500
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})  # as app/analytics/params.quoted


def _out(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def _usage(label: str, usage: Any) -> None:
    _out(
        f"{label}: model {usage.model_requested} -> {usage.model_served}, effort {usage.effort}, "
        f"input {usage.input_tokens}, output {usage.output_tokens}, cache read "
        f"{usage.cache_read_tokens}, cache write {usage.cache_write_tokens}, "
        f"est. cost US${usage.est_cost_usd}, {usage.llm_ms} ms"
        + (", served by fallback" if usage.fallback_used else "")
    )


def visible(text: str) -> str:
    """Text without control, format or separator characters (no terminal escapes)."""
    return "".join(ch for ch in text if unicodedata.category(ch) not in _HIDDEN)


def api_error(exc: BaseException) -> tuple[int | None, str]:
    """The HTTP status and Anthropic's message of a failed call, as one line, keys masked.

    The client raises an Appendix C error from the SDK's exception (__cause__)."""
    cause = exc.__cause__ if exc.__cause__ is not None else exc
    status = getattr(cause, "status_code", None)
    body = getattr(cause, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str):
        message = str(getattr(cause, "message", "") or type(cause).__name__)
    message = visible(_KEY_LIKE.sub("[key]", " ".join(message.split())))
    return status if isinstance(status, int) else None, message[:_MESSAGE_CHARS]


def error_line(exc: BaseException) -> str:
    status, message = api_error(exc)
    cause = exc.__cause__ if exc.__cause__ is not None else exc
    return f"API error {status if status is not None else '-'} ({type(cause).__name__}): {message}"


def is_grammar_refusal(exc: BaseException) -> bool:
    status, message = api_error(exc)
    return status == 400 and GRAMMAR_REFUSAL.search(message) is not None


def find_level(client: Any, system: str) -> tuple[Any, Any] | None:
    """The first strictness level the API accepts and the usage of its probe, or None.

    Raises the client's error for anything but a grammar-size refusal."""
    from app.ai.tool_schemas import grammar_size
    from app.ai.tools import LEVELS, STRICT_TOOLS, tool_definitions
    from app.errors import LlmBusyError, LlmUnavailableError

    for level in LEVELS:
        tools = tool_definitions(level)
        label = (
            f"Level {level} ({len(STRICT_TOOLS[level])} strict tools, grammar_size "
            f"{grammar_size(tools)})"
        )
        try:
            reply = client.create(
                system=system,
                messages=[{"role": "user", "content": PROBE_MESSAGE}],
                tools=tools,
                max_tokens=PROBE_MAX_TOKENS,
            )
        except (LlmBusyError, LlmUnavailableError) as exc:
            if not is_grammar_refusal(exc):
                raise
            _out(f"{label}: refused. {error_line(exc)}")
            continue
        _out(f"{label}: accepted.")
        _usage(f"Probe at level {level}", reply.usage)
        return level, reply.usage
    return None


def _demo() -> tuple[Any, Any, dict[str, list[Any]]]:
    """The demo dataset as the tools see it, built locally like an upload."""
    from app.analytics.contract import ToolContext
    from app.analytics.params import DatasetContext
    from app.config import get_settings
    from app.frames.loader import read_parquet_frame
    from app.ingestion.csv_reader import read_csv
    from app.ingestion.pipeline import to_parquet
    from app.profiling import profile_table
    from app.schemas.datasets import CONFIRM_BELOW, DatasetColumn

    raw = (ROOT / "sample-data" / "demo_retail_clean.csv").read_bytes()
    profiled = profile_table(read_csv(raw, get_settings()))
    frame = read_parquet_frame(to_parquet(profiled))
    columns = [
        DatasetColumn(
            position=c.position,
            column_name=c.name,
            source_name=c.source_name,
            inferred_type=c.inferred_type,
            suggested_role=c.suggested_role,
            role_confidence=c.role_confidence,
            needs_confirmation=c.role_confidence < CONFIRM_BELOW,
            confirmed_role=None,
            description=None,
            unit=None,
        )
        for c in profiled.profile.columns
    ]
    samples = {c.name: list(c.sample_values) for c in profiled.profile.columns}
    # Relative periods are the real calendar: the check asks on the evaluation's pinned day.
    from eval.clock import EVAL_TODAY

    ctx = ToolContext(
        DatasetContext(columns=columns, frame=frame),
        time_zone="America/Toronto",
        anchor="today",
        today=EVAL_TODAY,
    )
    return ctx, columns, samples


def run(*, find: bool = False) -> int:
    return guarded(lambda: _check(find=find))


def guarded(action: Callable[[], int]) -> int:
    """Run action; an API error or a refused tool call becomes one line and exit code 1."""
    from app.analytics.params import ParameterError
    from app.errors import LlmBusyError, LlmUnavailableError

    try:
        return action()
    except (LlmBusyError, LlmUnavailableError) as exc:
        _out(error_line(exc))
        return 1
    except ParameterError as exc:  # a tool call that does not decode or validate
        _out(f"Tool call refused: {visible(str(exc))}")
        return 1


def _check(*, find: bool) -> int:
    from app.ai.client import ClaudeClient
    from app.ai.context import load_prompt
    from app.ai.tool_schemas import grammar_size, schema_counts
    from app.ai.tools import STRICT_LEVEL, tool_definitions
    from app.config import get_settings

    if QUESTION not in (ROOT / "eval" / "questions.yaml").read_text(encoding="utf-8"):
        _out(f"{QUESTION_ID} changed in eval/questions.yaml; update this script first.")
        return 1
    settings = get_settings().model_copy(
        update={"anthropic_max_retries": 0, "anthropic_timeout_s": FIRST_CALL_TIMEOUT_S}
    )
    client = ClaudeClient(settings)
    system = load_prompt("routing_system.md")
    _out(
        f"Model {settings.anthropic_model}, effort {settings.llm_effort}, prompt version "
        f"{settings.prompt_version}"
    )
    level, costs = STRICT_LEVEL, []
    if find:
        found = find_level(client, system)
        if found is None:
            _out("No level was accepted, not even D (no strict tools).")
            return 1
        level, probe = found
        costs.append(probe.est_cost_usd)
    tools = tool_definitions(level)
    _out(
        f"Level {level}: strict schema counts {schema_counts(tools)}, grammar_size "
        f"{grammar_size(tools)}"
    )
    code = _route_and_explain(client, system, tools, costs)
    _out(f"Level {level}; total est. cost: US${sum(c for c in costs if c is not None)}")
    return code


def _route_and_explain(client: Any, system: str, tools: list[Any], costs: list[Any]) -> int:
    """The routing call for S01, the chosen tool on the demo data, then the explanation."""
    from app.ai.context import BusinessProfile, RoutingInput, routing_context
    from app.ai.tools import CONTROL_TOOLS, parse_tool_call
    from app.analytics.params import calendar_dates, date_column
    from app.analytics.registry import run_tool
    from app.presentation.format import present
    from eval.clock import EVAL_TODAY

    ctx, columns, samples = _demo()
    days = calendar_dates(ctx.frame[date_column(ctx.data).column_name])
    covers = (days.min().date(), days.max().date())
    types = {c.column_name: c.inferred_type for c in columns}
    _out(f"Question {QUESTION_ID}: {QUESTION}")
    routing = client.create(
        system=system,
        messages=[
            {
                "role": "user",
                "content": routing_context(
                    RoutingInput(
                        question=QUESTION,
                        business=BusinessProfile(business_name="Demo Retail"),
                        dataset_name="demo_retail_clean.csv",
                        row_count=len(ctx.frame),
                        columns=columns,
                        today=EVAL_TODAY,
                        data_covers=covers,
                        samples=samples,
                    )
                ),
            }
        ],
        tools=tools,
    )
    _usage("Routing call", routing.usage)
    costs.append(routing.usage.est_cost_usd)
    if routing.kind != "ok" or not routing.tool_calls():
        _out(
            f"No tool call: reply {routing.kind}, stop_reason {routing.stop_reason}, "
            f"text {routing.text()[:300]!r}"
        )
        return 1
    tool_call = routing.tool_calls()[0]
    name, params = parse_tool_call(tool_call.name, tool_call.input, types)
    arguments = params.model_dump(mode="json")
    _out(visible(f"Tool: {name} {json.dumps(arguments)}"))
    if name in CONTROL_TOOLS:
        _out("A control tool was chosen; no explanation call is made.")
        return 0
    presented = present(run_tool(name, arguments, ctx), "en-CA", "CAD", types)
    _out(f"Result values: {json.dumps(presented.display.values, ensure_ascii=False)}")
    return _explain(client, presented, costs)


def _explain(client: Any, presented: Any, costs: list[Any]) -> int:
    from app.ai.context import explanation_context, load_prompt
    from app.ai.explain import check_draft
    from app.presentation.answer import draft_schema

    explanation = client.create(
        system=load_prompt("explanation_system.md"),
        messages=[{"role": "user", "content": explanation_context(QUESTION, presented)}],
        output_schema=draft_schema(),
        max_tokens=client.explain_max_tokens,
    )
    _usage("Explanation call", explanation.usage)
    costs.append(explanation.usage.est_cost_usd)
    if explanation.kind != "ok":
        _out(f"Explanation reply {explanation.kind}, stop_reason {explanation.stop_reason}")
        return 1
    answer, reason = check_draft(explanation.text(), presented)
    if answer is None:
        _out(f"The draft failed its checks ({reason}); the app would regenerate once.")
        _out(f"Raw draft: {explanation.text()[:1500]!r}")
        return 1
    _out("Answer (sanitised, within the limits, grounded):")
    _out(json.dumps(answer.model_dump(), indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "--live":
        sys.stderr.write(
            "Refusing to run: this script makes real, paid Claude API calls. The owner runs it "
            "with --live as the first argument:\n    uv run python eval/check_ai_live.py --live\n"
        )
        return 2
    options = argv[1:]
    if any(o != FIND_LEVEL for o in options):
        sys.stderr.write(f"Unknown option; the only one after --live is {FIND_LEVEL}.\n")
        return 2
    sys.path.insert(0, str(ROOT))
    return run(find=FIND_LEVEL in options)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
