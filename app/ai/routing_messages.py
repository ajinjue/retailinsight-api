"""The messages the routing loop sends back to Claude (app/ai/orchestrator.py): the reply as
an assistant turn, the retry nudge and the tool-call errors."""

from __future__ import annotations

from typing import Any

from anthropic.types.beta import BetaMessageParam, BetaToolUseBlock

from app.ai.client import LlmReply
from app.ai.context import load_prompt

ROUTING_RETRY = "routing_retry.md"


def assistant_turn(reply: LlmReply) -> BetaMessageParam:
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


def has_content(reply: LlmReply) -> bool:
    """Whether a reply has non-empty text or a tool call (thinking alone may be dropped)."""
    return any(
        block.type == "tool_use" or (block.type == "text" and block.text.strip())
        for block in reply.message.content
    )


def nudge() -> BetaMessageParam:
    return {"role": "user", "content": load_prompt(ROUTING_RETRY)}


def tool_errors(calls: list[BetaToolUseBlock], message: str) -> BetaMessageParam:
    """One error result per tool call: the first names the problem (paths only)."""
    results: list[Any] = []
    for i, call in enumerate(calls):
        text = message if i == 0 else "Not run: call exactly one tool."
        results.append(
            {"type": "tool_result", "tool_use_id": call.id, "content": text, "is_error": True}
        )
    return {"role": "user", "content": results}
