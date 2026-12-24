"""The CI smoke run's client: recorded replies when the owner has recorded them, otherwise
SYNTHETIC scripted replies (eval/scripted.py), labelled as such.

Synthetic replies test the harness and the app's handling of well-formed replies, never the
model: their results go to a temporary folder with meta "synthetic": true, which
eval/compare.py refuses. They are never written to tests/cassettes/ (real calls only).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.ai.client import ClaudeClient
from eval.items import SKIP_PHASE, Item, read_items, select
from eval.run_eval import CASSETTES, DEFAULT_EFFORT, DEFAULT_MODEL, RunOptions, RunState, run
from eval.scripted import responder
from eval.world import ReplayTransport, ScriptedTransport, World, claude_client, eval_settings

MODEL = "claude-opus-5-5"
EFFORT = "medium"
# Ten items: the three smoke items and one of every other kind (one injection with HTML and
# a Markdown link in the data, one follow-up, one enrichment, one French variant), plus a
# phase-6 item that must be reported as skipped. No item of questions.yaml waits for a phase
# any more (E05 became active on 2026-12-23), so the harness marks a copy of E05 as phase 6
# to keep the skip path tested.
SMOKE_CI_IDS = ("S01", "A01", "U02", "S12", "S19", "I01", "I02", "F03", "E01", "S08-FR")
SKIPPED_ID = "E05"  # marked phase 6 here only (as_skipped)


def as_skipped(items: Sequence[Item]) -> list[Item]:
    """The items, with SKIPPED_ID marked as waiting for phase 6 (a stand-in for one)."""
    return [replace(i, phase=SKIP_PHASE) if i.id == SKIPPED_ID else i for i in items]


def cassette(prompt_version: str, item_id: str) -> Path:
    # The owner records the smoke items on the app's default model (eval/run_eval.py), so
    # the replay looks there, whatever model the synthetic run is priced as (TD-065).
    return CASSETTES / prompt_version / f"{DEFAULT_MODEL}-{DEFAULT_EFFORT}" / f"{item_id}.json"


class CiClients:
    """Per item: the recorded replies if they exist for this prompt version, else synthetic."""

    def __init__(self, tokens: tuple[int, int] = (0, 0), *, recorded: bool | None = None) -> None:
        self.tokens = tokens
        self.kinds: dict[str, str] = {}
        # Cost tests set tokens: they need the synthetic replies' fixed usage, never a
        # recording's real one, so they replay no cassette unless told to.
        self.recorded = tokens == (0, 0) if recorded is None else recorded

    def __call__(self, item: Item, world: World) -> ClaudeClient:
        path = cassette(world.settings.prompt_version, item.id)
        if self.recorded and path.is_file():
            replies = json.loads(path.read_text(encoding="utf-8"))["replies"]
            self.kinds[item.id] = "recorded"
            return claude_client(world.settings, ReplayTransport(replies))
        self.kinds[item.id] = "synthetic"
        scripted = responder(item, world, MODEL, self.tokens)
        return claude_client(world.settings, ScriptedTransport(scripted))


def synthetic_run(
    out: Path,
    ids: Sequence[str] = (*SMOKE_CI_IDS, SKIPPED_ID),
    *,
    max_cost: Decimal = Decimal("2.00"),
    tokens: tuple[int, int] = (0, 0),
    high: dict[str, Decimal] | None = None,
    clients: Any = None,
) -> tuple[RunState, CiClients]:
    items = as_skipped(select(read_items(), ",".join(ids)))
    settings = eval_settings(model=MODEL, effort=EFFORT)
    chosen = clients or CiClients(tokens)
    meta = {
        "model": MODEL,
        "effort": EFFORT,
        "prompt_version": settings.prompt_version,
        "questions_sha256": "synthetic",
        "filter": ",".join(ids),
        "scope": "subset",
        "started_at": "synthetic",
        "complete": False,
        "synthetic": True,
        "stop_reason": None,
    }
    state = RunState(meta)
    run(items, state, out, RunOptions(settings, chosen, max_cost, high or {}))
    return state, chosen
