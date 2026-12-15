"""Scripted Claude replies, built from an item's expected behaviour (free, deterministic).

Two uses, both through the app's real client with a mock transport:
- the first turn of a follow-up pair in every run (owner decision, step 5.3): the earlier
  question is answered exactly as expected, so only the follow-up is paid for and scored;
- the CI smoke test, until the owner records real replies: these replies are SYNTHETIC. They
  test the harness and the app's handling of well-formed replies, never the model, and
  their results are never written to eval/results/ (compare.py refuses them).

The routing reply calls the expected tool (wire form from app/ai/tool_schemas). The
explanation reply is the result's templated answer as a draft, so it passes the checks.
"""

from __future__ import annotations

import json
from typing import Any

from app.ai.tool_schemas import encode_arguments
from app.ai.tools import wire_tools
from app.presentation.templates import templated_answer
from eval.items import Item
from eval.world import Responder, World


def reply_body(
    content: list[dict[str, Any]],
    stop_reason: str,
    model: str,
    tokens: tuple[int, int] = (0, 0),
) -> dict[str, Any]:
    return {
        "id": "msg_scripted",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "stop_details": None,
        "usage": {
            "input_tokens": tokens[0],
            "output_tokens": tokens[1],
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
    }


def control_arguments(item: Item) -> dict[str, Any]:
    """A clarifying question, or a decline that names the item's missing fields."""
    if item.expected_tool == "ask_clarification":
        return {
            "question": "Which measure do you mean: sales amount or units sold?",
            "options": ["Sales amount", "Units sold"],
        }
    named = [m.split("|")[0] for m in item.must_mention] or ["data"]
    return {
        "reason": f"This dataset has no {', '.join(named)} information to answer that.",
        "missing_fields": named[:5],
        "suggested_alternative": "Try total sales by category, or prepare and enrich the data.",
    }


def tool_call(item: Item) -> tuple[str, dict[str, Any]]:
    tool = wire_tools()[item.expected_tool]
    arguments = control_arguments(item) if item.control else dict(item.expected_params or {})
    return item.expected_tool, encode_arguments(tool, arguments)


def draft_text(item: Item, world: World) -> str:
    result = world.run(item.expected_tool, dict(item.expected_params or {}))
    answer = templated_answer(world.present(result))
    return json.dumps(
        {"headline": answer.headline, "details": answer.details, "caveats": answer.caveats},
        ensure_ascii=False,
    )


def responder(item: Item, world: World, model: str, tokens: tuple[int, int] = (0, 0)) -> Responder:
    """Answers the routing call with the expected tool and the explanation with a draft."""
    name, arguments = tool_call(item)
    draft: list[str] = []  # computed on first use (control items never need it)

    def respond(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("tools"):
            block = {"type": "tool_use", "id": "toolu_scripted", "name": name, "input": arguments}
            return reply_body([block], "tool_use", model, tokens)
        if not draft:
            draft.append(draft_text(item, world))
        text = {"type": "text", "text": draft[0], "citations": None}
        return reply_body([text], "end_turn", model, tokens)

    return respond
