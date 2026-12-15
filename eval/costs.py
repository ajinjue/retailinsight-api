"""What a run would cost, before anything is called (the dry run and --max-cost).

Input tokens come from the real routing system prompt, the 12 tool definitions and the
explanation system prompt (characters / CHARS_PER_TOKEN, rounded up), plus the per-question
context (assumed sizes below). Output tokens (thinking included) are assumptions per effort.
Every paid call is counted: routing, the explanation, the share of routing retries and
explanation regenerations, and the French variants. Follow-up first turns are scripted
(free). Prices are app/config.MODEL_PRICES.

Two figures: "typical" (the system prompts read from the prompt cache after the first call)
and "high" (no cache hits, more output, more retries). Once a complete real run exists for
the same model, effort and prompt version, its measured cost per question replaces the
assumptions (typical = the mean, high = the dearest question, per kind).
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.ai.context import load_prompt
from app.ai.tools import tool_definitions
from app.config import MODEL_PRICES, ModelPrice
from eval.items import Item

CHARS_PER_TOKEN = 3.0  # conservative for the newer tokenizer (more tokens per character)
TOOL_USE_SYSTEM_TOKENS = 286  # added by the API when tools are sent (pricing page)
# Per-question context, in characters: (typical, high). Measured on the demo on 2026-12-15:
# routing context 2,121 characters, explanation context 324 to 1,287 (median 628); the high
# figures allow for a wider dataset and longer labels.
ROUTING_CONTEXT_CHARS = (2_500, 6_000)
FOLLOW_UP_EXTRA_CHARS = (1_000, 3_000)  # the earlier turn and its summary
EXPLANATION_CONTEXT_CHARS = (1_000, 4_000)
# Output tokens (thinking included) per call: (typical, high), by effort. Assumptions until
# a real run is recorded; the dry run then uses the measured costs instead.
OUTPUT_TOKENS: dict[str, dict[str, tuple[int, int]]] = {
    "low": {"routing": (300, 1_000), "explanation": (500, 1_500)},
    "medium": {"routing": (800, 2_000), "explanation": (1_300, 3_000)},
    "high": {"routing": (2_000, 5_000), "explanation": (2_500, 6_000)},
}
# Expected extra calls: a routing retry and an explanation regeneration (typical, high).
ROUTING_RETRY_SHARE = (0.10, 0.25)
REGENERATION_SHARE = (0.15, 0.35)


def tokens(chars: float) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


@dataclass(frozen=True)
class Prompts:
    routing_tokens: int  # system prompt + tool definitions + the API's tool-use prompt
    explanation_tokens: int


def prompt_sizes() -> Prompts:
    routing = len(load_prompt("routing_system.md")) + len(
        json.dumps(tool_definitions(), ensure_ascii=False, separators=(",", ":"))
    )
    return Prompts(
        tokens(routing) + TOOL_USE_SYSTEM_TOKENS, tokens(len(load_prompt("explanation_system.md")))
    )


def _price(model: str) -> ModelPrice:
    price = MODEL_PRICES.get(model)
    if price is None:
        raise ValueError(f"no price for {model} in app/config.MODEL_PRICES")
    return price


def _call(price: ModelPrice, cached: int, fresh: int, output: int, *, cache_hit: bool) -> Decimal:
    """One call: the cached prefix read (or written), the rest at the input price."""
    prefix = price.cache_read if cache_hit else price.cache_write_5m
    total = prefix * cached + price.input * fresh + price.output * output
    return total / Decimal(1_000_000)


def question_cost(item: Item, model: str, effort: str, prompts: Prompts, *, high: bool) -> Decimal:
    """The estimated cost of one item (0 for a skipped item)."""
    if item.skipped:
        return Decimal(0)
    price = _price(model)
    i = 1 if high else 0
    out = OUTPUT_TOKENS[effort]
    context = ROUTING_CONTEXT_CHARS[i] + (FOLLOW_UP_EXTRA_CHARS[i] if item.previous else 0)
    routing = _call(
        price, prompts.routing_tokens, tokens(context), out["routing"][i], cache_hit=not high
    )
    cost = routing * Decimal(str(1 + ROUTING_RETRY_SHARE[i]))
    if not item.control:
        explanation = _call(
            price,
            prompts.explanation_tokens,
            tokens(EXPLANATION_CONTEXT_CHARS[i]),
            out["explanation"][i],
            cache_hit=not high,
        )
        cost += explanation * Decimal(str(1 + REGENERATION_SHARE[i]))
    return cost


@dataclass(frozen=True)
class Estimate:
    model: str
    effort: str
    scored: int
    french: int
    skipped: int
    typical: Decimal
    high: Decimal
    per_question_high: dict[str, Decimal]  # item id -> high estimate
    source: str  # "assumptions" or the result file the measured costs came from

    @property
    def paid_questions(self) -> int:
        return self.scored + self.french

    def suggested_max_cost(self) -> Decimal:
        """A --max-cost that lets the run finish if every question costs its high estimate.

        The runner stops before a question when spent + max(2 x dearest so far, its high
        estimate) could pass the limit, so the margin is twice the dearest high estimate.
        Rounded up to 50 cents.
        """
        margin = 2 * max(self.per_question_high.values(), default=Decimal(0))
        return Decimal(math.ceil((self.high + margin) * 2 + Decimal("0.0001"))) / 2


def _measured(
    results_dir: Path, model: str, effort: str, prompt_version: str
) -> tuple[dict[str, tuple[Decimal, Decimal]], str] | None:
    """Mean and highest cost per question kind (control or answer) from the latest complete
    full real run with the same configuration (never a subset such as the smoke items)."""
    candidates = []
    for path in sorted(results_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        meta = data.get("meta", {})
        if (
            meta.get("complete")
            and meta.get("scope") == "full"
            and not meta.get("synthetic")
            and (meta.get("model"), meta.get("effort"), meta.get("prompt_version"))
            == (model, effort, prompt_version)
        ):
            candidates.append((path, data))
    if not candidates:
        return None
    path, data = candidates[-1]
    by_kind: dict[str, list[Decimal]] = {"control": [], "answer": []}
    for record in data.get("records", []):
        cost = (record.get("telemetry") or {}).get("cost_usd")
        if cost is None or record.get("status") == "skipped":
            continue
        kind = (
            "control"
            if record.get("expected_tool") in ("ask_clarification", "report_unsupported")
            else "answer"
        )
        by_kind[kind].append(Decimal(str(cost)))
    if not all(by_kind.values()):
        return None
    stats = {k: (sum(v, Decimal(0)) / len(v), max(v)) for k, v in by_kind.items()}
    return stats, path.name


def estimate(
    items: Sequence[Item],
    model: str,
    effort: str,
    *,
    results_dir: Path | None = None,
    prompt_version: str = "",
) -> Estimate:
    prompts = prompt_sizes()
    measured = (
        _measured(results_dir, model, effort, prompt_version) if results_dir is not None else None
    )
    typical = Decimal(0)
    high = Decimal(0)
    per_high: dict[str, Decimal] = {}
    for item in items:
        if measured is not None and not item.skipped:
            mean, top = measured[0]["control" if item.control else "answer"]
            t, h = mean, top
        else:
            t = question_cost(item, model, effort, prompts, high=False)
            h = question_cost(item, model, effort, prompts, high=True)
        typical += t
        high += h
        per_high[item.id] = h
    return Estimate(
        model,
        effort,
        sum(i.scored for i in items),
        sum(i.french_variant and not i.skipped for i in items),
        sum(i.skipped for i in items),
        typical.quantize(Decimal("0.0001")),
        high.quantize(Decimal("0.0001")),
        per_high,
        measured[1] if measured is not None else "assumptions",
    )


def describe(est: Estimate, max_cost: Decimal) -> list[str]:
    lines = [
        f"Model {est.model}, effort {est.effort}",
        f"Items: {est.scored} scored, {est.french} French variants (formatting), "
        f"{est.skipped} skipped (phase 6); {est.paid_questions} paid questions",
        f"Estimated cost: typical US${est.typical}, high US${est.high} "
        f"(from {est.source}; every paid call, retries included)",
    ]
    if est.high > max_cost:
        lines.append(
            f"WARNING: this run could pass --max-cost US${max_cost}. To let it finish, use "
            f"--max-cost {est.suggested_max_cost()}"
        )
    return lines


def as_json(est: Estimate) -> dict[str, Any]:
    return {
        "model": est.model,
        "effort": est.effort,
        "scored": est.scored,
        "french": est.french,
        "skipped": est.skipped,
        "typical_usd": str(est.typical),
        "high_usd": str(est.high),
        "source": est.source,
    }
