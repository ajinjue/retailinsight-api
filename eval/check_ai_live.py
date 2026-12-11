"""Live check of the AI building blocks: two real Claude API calls. Costs money (owner only).

Usage (the owner runs it; Claude Code never does):
    uv run python eval/check_ai_live.py --live

It refuses to run unless --live is the first argument, before the Anthropic SDK is even
imported. With it, it reads the key and model from .env (app/config.py), loads the demo CSV
locally (no database, no Storage), and sends:
1. one routing call with the real system prompt and the 12 strict tool schemas, for
   evaluation question S01, and runs the chosen tool on the demo data;
2. one explanation call with structured outputs (no regeneration).
It prints the tool call, the tokens and estimated cost of each call, and the checked answer
(sanitised, limits, grounding). Retries are off so nothing is paid twice; the timeout is
longer than in the app because the first call with new schemas compiles their grammar.
Expected cost on claude-opus-5-5: roughly US$0.03-0.10.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
QUESTION_ID = "S01"
QUESTION = "What were total sales last month?"  # eval/questions.yaml, S01
FIRST_CALL_TIMEOUT_S = 240.0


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
    ctx = ToolContext(DatasetContext(columns=columns, frame=frame), time_zone="America/Toronto")
    return ctx, columns, samples


def run() -> int:
    from app.ai.client import ClaudeClient
    from app.ai.context import (
        BusinessProfile,
        RoutingInput,
        explanation_context,
        load_prompt,
        routing_context,
    )
    from app.ai.explain import check_draft
    from app.ai.tool_schemas import decode_arguments, schema_counts
    from app.ai.tools import CONTROL_TOOLS, tool_definitions, wire_tools
    from app.analytics.params import calendar_dates, date_column
    from app.analytics.registry import run_tool
    from app.config import get_settings
    from app.presentation.answer import draft_schema
    from app.presentation.format import present

    if QUESTION not in (ROOT / "eval" / "questions.yaml").read_text(encoding="utf-8"):
        _out(f"{QUESTION_ID} changed in eval/questions.yaml; update this script first.")
        return 1
    settings = get_settings().model_copy(
        update={"anthropic_max_retries": 0, "anthropic_timeout_s": FIRST_CALL_TIMEOUT_S}
    )
    client = ClaudeClient(settings)
    ctx, columns, samples = _demo()
    anchor = calendar_dates(ctx.frame[date_column(ctx.data).column_name]).max().date()
    tools = tool_definitions()
    _out(
        f"Model {settings.anthropic_model}, effort {settings.llm_effort}, prompt version "
        f"{settings.prompt_version}; strict schema counts {schema_counts(tools)}"
    )
    _out(f"Question {QUESTION_ID}: {QUESTION}")

    routing = client.create(
        system=load_prompt("routing_system.md"),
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
                        anchor_date=anchor,
                        samples=samples,
                    )
                ),
            }
        ],
        tools=tools,
    )
    _usage("Routing call", routing.usage)
    if routing.kind != "ok" or not routing.tool_calls():
        _out(
            f"No tool call: reply {routing.kind}, stop_reason {routing.stop_reason}, "
            f"text {routing.text()[:300]!r}"
        )
        return 1
    tool_call = routing.tool_calls()[0]
    arguments = decode_arguments(wire_tools()[tool_call.name], dict(tool_call.input))
    _out(f"Tool: {tool_call.name} {json.dumps(arguments, default=str)}")
    if tool_call.name in CONTROL_TOOLS:
        _out("A control tool was chosen; no explanation call is made.")
        return 0

    result = run_tool(tool_call.name, arguments, ctx)
    types = {c.column_name: c.inferred_type for c in columns}
    presented = present(result, "en-CA", "CAD", types)
    _out(f"Result values: {json.dumps(presented.display.values, ensure_ascii=False)}")

    explanation = client.create(
        system=load_prompt("explanation_system.md"),
        messages=[{"role": "user", "content": explanation_context(QUESTION, presented)}],
        output_schema=draft_schema(),
        max_tokens=client.explain_max_tokens,
    )
    _usage("Explanation call", explanation.usage)
    total = [u.est_cost_usd for u in (routing.usage, explanation.usage)]
    _out(f"Total est. cost: US${sum(c for c in total if c is not None)}")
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
    sys.path.insert(0, str(ROOT))
    return run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
