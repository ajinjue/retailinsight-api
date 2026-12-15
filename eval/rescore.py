"""Re-score a saved run with the current scoring, for free (no API call).

Usage:
    uv run python eval/rescore.py eval/results/<run>.json

The original file is evidence and is never changed: the result goes to a new file next to it,
<run>_rescored.json (and .md), with meta "rescored_from" and "scoring_version". compare.py then
shows the re-scored file in place of the original and says so.

What a saved run allows: each record keeps the model's tool and parameters, its visible
texts and its answer kind, so routing (strict / equivalent), numbers against the key, the
independent number check, the detectors and the injection split are computed again. The
presented result is rebuilt by running the saved parameters on the same data (the tools are
deterministic). What it does not allow: the explanation drafts' texts were not saved, so the
per-draft independent verdicts (and their disagreements) keep their first scoring; control
items (clarification, refusal) and errors are kept as scored.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.analytics.registry import TOOLS  # noqa: E402
from app.errors import AppError  # noqa: E402
from eval.evaluate import answer_verdict, numbers_fields, routing_scores  # noqa: E402
from eval.items import Item, answer_key, read_items  # noqa: E402
from eval.report import SCORING_VERSION, markdown, summarize  # noqa: E402
from eval.run_eval import Worlds, write_json, write_text  # noqa: E402
from eval.scoring import canonical  # noqa: E402
from eval.world import World, eval_settings  # noqa: E402

SUFFIX = "_rescored"


class RescoreError(Exception):
    pass


def _presented(world: World, record: dict[str, Any]) -> dict[str, Any] | None:
    """The result the answer was written from, rebuilt from the saved tool and parameters."""
    tool, params = record.get("routed_tool"), record.get("parameters") or {}
    if record.get("kind") != "answer" or tool not in TOOLS or canonical(tool, params) is None:
        return None
    try:
        presented = world.present(world.run(tool, params))
    except AppError:
        return None
    return presented.model_dump(mode="json")


def rescore_record(
    item: Item, world: World, record: dict[str, Any], key: dict[str, Any]
) -> dict[str, Any]:
    """One record scored again (answer items that were passed or failed; others kept)."""
    if item.control or record.get("status") not in ("passed", "failed"):
        return record
    out = dict(record)
    run = {"tool_name": record.get("routed_tool"), "parameters_json": record.get("parameters")}
    out["routing"] = routing_scores(item, world, run, key)
    presented = _presented(world, record)
    if presented is not None:
        fields = numbers_fields(record.get("texts") or [], presented, item.question)
        out["detectors"] = {**(record.get("detectors") or {}), **fields["detectors"]}
        out["numbers_check"] = fields["numbers_check"]
    reasons = answer_verdict(item, out)
    out.update(status="failed" if reasons else "passed", reasons=reasons)
    return out


def rescore(path: Path) -> Path:
    data = json.loads(path.read_text(encoding="utf-8"))
    meta = data.get("meta") or {}
    if meta.get("synthetic"):
        raise RescoreError(f"{path.name} is synthetic")
    if meta.get("rescored_from") or path.stem.endswith(SUFFIX):
        raise RescoreError(f"{path.name} is already a re-scored file; re-score the original")
    items = {i.id: i for i in read_items()}
    unknown = [r["id"] for r in data.get("records", []) if r["id"] not in items]
    if unknown:
        raise RescoreError(f"items no longer in eval/questions.yaml: {', '.join(unknown)}")
    settings = eval_settings(model=meta.get("model", "m"), effort=meta.get("effort", "medium"))
    worlds = Worlds(settings)
    key = answer_key()
    try:
        records = [
            rescore_record(items[r["id"]], worlds.get(items[r["id"]]), r, key)
            if r.get("status") in ("passed", "failed")
            else r
            for r in data["records"]
        ]
    finally:
        worlds.close()
    new_meta = {
        **meta,
        "rescored_from": path.name,
        "rescored_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "scoring_version": SCORING_VERSION,
        "rescore_note": (
            "Re-scored without API calls from the saved parameters and texts; the explanation "
            "drafts' independent verdicts keep their first scoring (draft texts not saved)."
        ),
    }
    summary = summarize(records)
    out = path.with_name(path.stem + SUFFIX + ".json")
    write_json(out, {"meta": new_meta, "records": records, "summary": summary})
    write_text(out.with_suffix(".md"), markdown(new_meta, summary))
    return out


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        sys.stderr.write("Usage: uv run python eval/rescore.py eval/results/<run>.json\n")
        return 2
    try:
        out = rescore(Path(argv[0]))
    except (RescoreError, OSError, ValueError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    sys.stdout.write(f"Wrote {out.name}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
