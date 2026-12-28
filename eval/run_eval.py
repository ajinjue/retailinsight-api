"""Run the evaluation set through the real orchestrator (PRD 15.3, step 5.3).

Usage:
    uv run python eval/run_eval.py [--model M] [--effort E] [--filter F] [--max-cost USD]
        Dry run: prints the item counts and the estimated cost; calls nothing, reads no key.
    uv run python eval/run_eval.py --live [same options] [--record] [--resume FILE]
        Real, paid Claude API calls (owner only). --live must be the first argument.

The questions run through app/ai/orchestrator.answer_question (not HTTP) over in-memory
stand-ins for the database and Storage (eval/world.py): nothing is written to Supabase, and
the settings point Supabase at an unroutable address. Only the Anthropic key is read, from
the environment or .env, and only with --live.

- --filter smoke | <category> | french_variant | <id,id,...>  (default: every item)
- --max-cost (default US$2.00) covers the whole run, including a resumed run's earlier part:
  before each question the run stops when the spent cost plus max(2 x the dearest question so
  far, that question's high estimate) could pass it. The partial result is saved and marked
  incomplete.
- Results are saved after every question to eval/results/<UTC time>_<model>_<effort>.json
  (and a .md summary). A rate limit, overload, timeout or network error makes that item
  "error" (not a wrong answer) and the run incomplete; an authentication, billing or
  invalid-request error stops the run at once.
- --resume FILE runs the items FILE did not finish into a new file (FILE is evidence and
  is never changed); it refuses when the model, effort, prompt version or questions file
  differ.
- --record saves each live item's replies to tests/cassettes/<prompt version>/<model>-<effort>/
  for the CI smoke test (reply bodies only, no headers or keys). A cassette whose text holds
  anything shaped like a secret (an Anthropic key, an x-api-key or authorization header, a
  bearer token, a JWT, a Supabase secret key, or any configured secret) is not written, and
  the run says which pattern matched; tests/eval/test_cassettes_safe.py scans every
  committed cassette the same way.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
# Run as a script, Python puts eval/ (not the project root) on sys.path.
sys.path.insert(0, str(ROOT))

from pydantic import SecretStr, ValidationError  # noqa: E402
from pydantic_settings import BaseSettings, SettingsConfigDict  # noqa: E402

from app.ai.client import ClaudeClient  # noqa: E402
from eval import costs  # noqa: E402
from eval.evaluate import crashed_record, run_item, skipped_record  # noqa: E402
from eval.injection_data import DEMO_CSV, injected_profile, injection_csv  # noqa: E402
from eval.items import (  # noqa: E402
    Item,
    ItemError,
    answer_key,
    answer_key_hash,
    questions_hash,
    read_items,
    select,
)
from eval.report import SCORING_VERSION, markdown, summarize  # noqa: E402
from eval.scripted import responder  # noqa: E402
from eval.world import Probe, ScriptedTransport, World, build_world, claude_client, eval_settings  # noqa: E402

RESULTS = ROOT / "eval" / "results"
CASSETTES = ROOT / "tests" / "cassettes"
DEFAULT_MODEL = "claude-haiku-5-5"  # the app default (app/config.py)
DEFAULT_EFFORT = "medium"
DEFAULT_MAX_COST = Decimal("2.00")
EFFORTS = ("low", "medium", "high")
REFUSAL = (
    "Dry run only. Add --live as the first argument for real, paid Claude API calls (owner only).\n"
)


class LiveKey(BaseSettings):
    """Only the Anthropic key, from the environment or .env (never printed)."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )
    anthropic_api_key: SecretStr | None = None


class UsageError(Exception):
    pass


def _out(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="eval/run_eval.py", add_help=True)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--effort", default=DEFAULT_EFFORT, choices=EFFORTS)
    parser.add_argument("--filter", default=None)
    parser.add_argument("--max-cost", default=str(DEFAULT_MAX_COST))
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--resume", default=None)
    args = parser.parse_args(list(argv))
    try:
        args.max_cost = Decimal(args.max_cost)
    except InvalidOperation as exc:
        raise UsageError("--max-cost must be a number of US dollars") from exc
    if args.max_cost <= 0:
        raise UsageError("--max-cost must be positive")
    return args


# ----- the run -----


@dataclass
class RunState:
    meta: dict[str, Any]
    records: list[dict[str, Any]] = field(default_factory=list)
    earlier_cost: Decimal = Decimal(0)

    def spent(self) -> Decimal:
        """What this run's own questions cost (a resumed run's earlier part is earlier_cost)."""
        return sum(
            (
                Decimal(r["telemetry"]["cost_usd"])
                for r in self.records
                if not r.get("resumed") and (r.get("telemetry") or {}).get("cost_usd") is not None
            ),
            Decimal(0),
        )

    def dearest(self) -> Decimal:
        values = [
            Decimal(r["telemetry"]["cost_usd"])
            for r in self.records
            if (r.get("telemetry") or {}).get("cost_usd") is not None
        ]
        return max(values, default=Decimal(0))


def write_text(path: Path, text: str) -> None:
    """Write through a temporary file and an atomic rename, so an interrupted save never leaves a
    truncated evidence file."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(path)


def write_json(path: Path, data: Any) -> None:
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, default=str)
    write_text(path, text + "\n")


def save(state: RunState, path: Path) -> None:
    """The result file and its summary, rewritten after every question."""
    summary = summarize(state.records)
    write_json(path, {"meta": state.meta, "records": state.records, "summary": summary})
    write_text(path.with_suffix(".md"), markdown(state.meta, summary))


ClientFor = Callable[[Item, World], ClaudeClient]


@dataclass
class Worlds:
    """The worlds (demo, enriched demo, injection; per locale), built on first use."""

    settings: Any
    built: dict[tuple[str, str], World] = field(default_factory=dict)

    def get(self, item: Item) -> World:
        key = (item.dataset, item.locale)
        if key not in self.built:
            if item.dataset == "injection":
                csv = injection_csv()
                profile = injected_profile(item.locale)
            else:
                csv = DEMO_CSV.read_bytes()
                profile = None
            self.built[key] = build_world(
                f"{item.dataset}-{item.locale}",
                csv,
                self.settings,
                locale=item.locale,
                profile=profile,
                enriched=item.dataset == "demo_enriched",
            )
        return self.built[key]

    def close(self) -> None:
        for world in self.built.values():
            world.close()


def earlier_items(item: Item, by_id: dict[str, Item]) -> list[Item]:
    """The questions asked before a follow-up, oldest first (a follow-up may follow another:
    F07 follows F06, the click on P02's button)."""
    chain: list[Item] = []
    previous = by_id.get(item.previous) if item.previous else None
    while previous is not None and previous not in chain:
        chain.insert(0, previous)
        previous = by_id.get(previous.previous) if previous.previous else None
    return chain


def scripted_first_turn(model: str) -> Callable[[Item, World], ClaudeClient]:
    def make(item: Item, world: World) -> ClaudeClient:
        return claude_client(world.settings, ScriptedTransport(responder(item, world, model)))

    return make


@dataclass
class RunOptions:
    settings: Any
    client_for: ClientFor
    max_cost: Decimal
    high: dict[str, Decimal]  # per item: its high cost estimate
    done: dict[str, dict[str, Any]] = field(default_factory=dict)  # finished earlier (resume)
    on_item: Callable[[dict[str, Any], Any], None] | None = None


def _budget_stop(state: RunState, item: Item, high: Decimal, max_cost: Decimal) -> str | None:
    """Why the next question may not start: it could pass --max-cost (the whole run's)."""
    spent = state.earlier_cost + state.spent()
    bound = max(2 * state.dearest(), high)
    if spent + bound > max_cost:
        return (
            f"--max-cost US${max_cost}: US${spent} spent, next question could cost up to US${bound}"
        )
    return None


def _record_stop(record: dict[str, Any], item: Item) -> str | None:
    """Why the run must stop after this item: an unknown cost or a fatal error."""
    telemetry = record.get("telemetry") or {}
    if telemetry.get("calls") and telemetry.get("cost_usd") is None:
        return (
            f"unknown cost at {item.id} (a model without a price in app/config.MODEL_PRICES "
            "served a call): --max-cost cannot be enforced"
        )
    if record.get("fatal"):
        what = ", ".join(record["reasons"])
        kind = "error" if what.startswith("unexpected") else "fatal API error"
        return f"{kind} ({what}) at {item.id}"
    return None


def run(items: Sequence[Item], state: RunState, path: Path, opts: RunOptions) -> RunState:
    """Every item in order; saves after each. Stops on max cost or a fatal API error."""
    settings, max_cost = opts.settings, opts.max_cost
    worlds = Worlds(settings)
    key = answer_key()
    by_id = {i.id: i for i in read_items()}
    first_turn = scripted_first_turn(settings.anthropic_model)
    try:
        for item in items:
            if item.id in opts.done:
                state.records.append({**opts.done[item.id], "resumed": True})
                continue
            if item.skipped:
                state.records.append(skipped_record(item))
                save(state, path)
                continue
            stop = _budget_stop(state, item, opts.high.get(item.id, Decimal(0)), max_cost)
            if stop is not None:
                state.meta["stop_reason"] = stop
                break
            chain = earlier_items(item, by_id)
            follow_up = (chain, first_turn) if chain else None
            probe = Probe()
            try:
                record, probe = run_item(
                    item, worlds.get(item), opts.client_for, follow_up, key=key, probe=probe
                )
            except Exception as exc:  # noqa: BLE001 - recorded, then the run stops and saves
                record = crashed_record(item, probe, exc)
            state.records.append(record)
            if opts.on_item is not None:
                opts.on_item(record, probe)
            save(state, path)
            _out(f"{item.id}: {record['status']} {' '.join(record.get('reasons') or [])}")
            stop = _record_stop(record, item)
            if stop is not None:
                state.meta["stop_reason"] = stop
                break
    finally:
        worlds.close()
    finished = {r["id"] for r in state.records if r["status"] != "error"}
    errors = [r["id"] for r in state.records if r["status"] == "error"]
    if errors and not state.meta.get("stop_reason"):
        state.meta["stop_reason"] = f"API errors at {', '.join(errors)}"
    state.meta["complete"] = all(i.id in finished for i in items) and not state.meta.get(
        "stop_reason"
    )
    state.meta["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    state.meta["total_cost_usd"] = str(state.earlier_cost + state.spent())
    save(state, path)
    return state


def new_meta(args: argparse.Namespace, settings: Any, items: Sequence[Item]) -> dict[str, Any]:
    return {
        "model": args.model,
        "effort": args.effort,
        "prompt_version": settings.prompt_version,
        "questions_sha256": questions_hash(),
        "answer_key_sha256": answer_key_hash(),
        "filter": args.filter,
        "scope": "full" if not args.filter or args.filter == "all" else "subset",
        "items": [i.id for i in items],
        "max_cost_usd": str(args.max_cost),
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "complete": False,
        "synthetic": False,
        "stop_reason": None,
        "scoring_version": SCORING_VERSION,
    }


def load_resume(path: Path, meta: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], Decimal]:
    """The finished records of an earlier run, and what all of it cost."""
    data = json.loads(path.read_text(encoding="utf-8"))
    old = data.get("meta", {})
    if old.get("synthetic"):
        raise UsageError("cannot resume a synthetic run")
    for name in (
        "model",
        "effort",
        "prompt_version",
        "questions_sha256",
        "answer_key_sha256",
        "filter",
    ):
        if old.get(name) != meta.get(name):
            raise UsageError(f"cannot resume: {name} differs from {path.name}")
    records = data.get("records", [])
    if not isinstance(records, list) or not all(
        isinstance(r, dict) and isinstance(r.get("id"), str) and r.get("status") in STATUSES
        for r in records
    ):
        raise UsageError(f"cannot resume: {path.name} has malformed records")
    done = {r["id"]: r for r in records if r["status"] in ("passed", "failed", "skipped")}
    spent = sum(
        (
            _cost(r["telemetry"]["cost_usd"], path)
            for r in records
            if not r.get("resumed") and (r.get("telemetry") or {}).get("cost_usd") is not None
        ),
        Decimal(0),
    )
    return done, spent + _cost(old.get("earlier_cost_usd", "0"), path)


STATUSES = ("passed", "failed", "error", "skipped")


def _cost(value: object, path: Path) -> Decimal:
    """A cost from a resumed file: finite and not negative, or the resume is refused (a
    negative cost would lift --max-cost)."""
    try:
        cost = Decimal(str(value))
    except InvalidOperation as exc:
        raise UsageError(f"cannot resume: {path.name} has an invalid cost") from exc
    if not cost.is_finite() or cost < 0:
        raise UsageError(f"cannot resume: {path.name} has an invalid cost")
    return cost


def result_path(meta: dict[str, Any], directory: Path | None = None) -> Path:
    directory = directory or RESULTS
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}_{meta['model']}_{meta['effort']}"
    if meta.get("scope") == "subset":
        name += "_subset"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.json"
    suffix = 1
    while True:
        try:  # reserve the name, so two runs in the same second never share a file
            with path.open("x", encoding="utf-8"):
                return path
        except FileExistsError:
            suffix += 1
            path = directory / f"{name}_{suffix}.json"


# What a secret looks like in a recorded file (names only are ever printed, never the match).
SECRET_PATTERNS = {
    "Anthropic key": re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"),
    "x-api-key header": re.compile(r"x-api-key", re.IGNORECASE),
    # Quotes may be JSON-escaped when a header sits inside a string ('\"Authorization\": ').
    "authorization header": re.compile(r"[\\\"']*authorization[\\\"']*\s*[:=]", re.IGNORECASE),
    "bearer token": re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE),
    # A JWT (a Supabase access token or legacy service_role key) with no "Bearer" before it.
    "JWT": re.compile(r"eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}"),
    "Supabase secret key": re.compile(r"sb_secret_[\w-]{8,}"),
}
MIN_KEY_CHARS = 8  # a shorter "key" would match ordinary text


def cassette_secrets(text: str, keys: Sequence[str] = ()) -> list[str]:
    """The names of the secret patterns found in a cassette's text (never the text). keys:
    every secret value configured for the run, also found JSON-escaped."""
    found = [name for name, pattern in SECRET_PATTERNS.items() if pattern.search(text)]
    long_keys = [key for key in keys if len(key) >= MIN_KEY_CHARS]
    if any(key in text or json.dumps(key)[1:-1] in text for key in long_keys):
        found.append("a configured secret")
    return found


def configured_secrets(settings: Any) -> list[str]:
    """Every SecretStr value of the settings (the API key, the Supabase keys and the rest)."""
    values = (getattr(settings, name) for name in type(settings).model_fields)
    return [v.get_secret_value() for v in values if isinstance(v, SecretStr)]


def cassette_writer(
    model: str, effort: str, prompt_version: str, keys: Sequence[str] = ()
) -> Callable[[dict[str, Any], Any], None]:
    folder = CASSETTES / prompt_version / f"{model}-{effort}"

    def write(record: dict[str, Any], probe: Any) -> None:
        # Only passed items: the CI smoke test replays cassettes and expects each to pass.
        if record["status"] != "passed" or not probe.calls:
            return
        body = {
            "item": record["id"],
            "model": model,
            "effort": effort,
            "prompt_version": prompt_version,
            "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "replies": [c.message for c in probe.calls],
        }
        text = json.dumps(body, indent=2, sort_keys=True, ensure_ascii=False, default=str)
        secrets = cassette_secrets(text, keys)
        if secrets:
            _out(f"Not recorded {record['id']}: it holds {', '.join(secrets)}.")
            return
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / f"{record['id']}.json", body)

    return write


def dry_run(args: argparse.Namespace, items: Sequence[Item], prompt_version: str) -> int:
    est = costs.estimate(
        items, args.model, args.effort, results_dir=RESULTS, prompt_version=prompt_version
    )
    _out("Evaluation dry run: nothing is called and no key is read.")
    for line in costs.describe(est, args.max_cost):
        _out(line)
    skipped = [i.id for i in items if i.skipped]
    french = [i.id for i in items if i.french_variant and not i.skipped]
    if skipped:
        _out(f"Skipped (never counted as passed): {', '.join(skipped)}")
    if french:
        _out(f"French variants (formatting, not in the category counts): {', '.join(french)}")
    command = "uv run python eval/run_eval.py --live"
    command += f" --model {args.model} --effort {args.effort}"
    if args.filter:
        command += f" --filter {args.filter}"
    needed = est.suggested_max_cost() if est.high > args.max_cost else args.max_cost
    command += f" --max-cost {needed}"
    _out(f"Owner's command: {command}")
    _out(REFUSAL.rstrip())
    return 0


def live_run(args: argparse.Namespace, items: Sequence[Item]) -> int:
    key = LiveKey().anthropic_api_key
    if key is None or not key.get_secret_value():
        raise UsageError("Set ANTHROPIC_API_KEY in .env first.")
    settings = eval_settings(api_key=key.get_secret_value(), model=args.model, effort=args.effort)
    meta = new_meta(args, settings, items)
    done: dict[str, dict[str, Any]] = {}
    earlier = Decimal(0)
    if args.resume:
        done, earlier = load_resume(Path(args.resume), meta)
        meta["resumed_from"] = Path(args.resume).name
        meta["earlier_cost_usd"] = str(earlier)
    est = costs.estimate(
        items, args.model, args.effort, results_dir=RESULTS, prompt_version=settings.prompt_version
    )
    meta["estimate"] = costs.as_json(est)
    path = result_path(meta)
    client = claude_client(settings)
    state = RunState(meta, earlier_cost=earlier)
    on_item = (
        cassette_writer(
            args.model, args.effort, settings.prompt_version, keys=configured_secrets(settings)
        )
        if args.record
        else None
    )
    opts = RunOptions(
        settings,
        lambda _item, _world: client,
        args.max_cost,
        est.per_question_high,
        done,
        on_item,
    )
    run(items, state, path, opts)
    state_text = "complete" if meta["complete"] else f"INCOMPLETE ({meta['stop_reason']})"
    _out(f"Saved {path.name}: {state_text}, US${meta['total_cost_usd']} in all")
    return 0 if meta["complete"] else 1


def main(argv: Sequence[str]) -> int:
    live = bool(argv) and argv[0] == "--live"
    rest = list(argv[1:] if live else argv)
    try:
        if "--live" in rest:
            raise UsageError("--live must be the first argument")
        args = parse_args(rest)
        items = select(read_items(), args.filter)
        if not items:
            raise UsageError("the filter chose no items")
        if not live:
            if args.record or args.resume:
                raise UsageError("--record and --resume need --live")
            from app.config import Settings

            version = Settings.model_fields["prompt_version"].default
            return dry_run(args, items, version)
        return live_run(args, items)
    except ValidationError as exc:  # never str(exc): it quotes the inputs, the key included
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors(include_input=False)
        )
        sys.stderr.write(f"Invalid settings: {problems}\n")
        return 2
    except (UsageError, ItemError, ValueError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
