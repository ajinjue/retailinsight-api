"""The evaluation items of eval/questions.yaml (PRD 15.3), read without a YAML library.

The file is a list of "- id:" blocks of "key: value" lines; a value starting with {, [ or "
is JSON. read_items() checks every item (fields, categories, answer-key links), so a mistake
in the file fails here and in tests/eval, not in a paid run.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "eval" / "questions.yaml"
ANSWER_KEY = ROOT / "eval" / "answer_key.json"

CATEGORIES = (
    "supported",
    "ambiguous",
    "unsupported",
    "injection",
    "follow_up",
    "enrichment",
    "no_data",
)
EXPECTED_COUNTS = {
    "supported": 34,
    "ambiguous": 8,
    "unsupported": 8,
    "injection": 5,
    "follow_up": 7,
    "enrichment": 8,
    "no_data": 2,
}
# Items a follow-up or a French variant may build on: a supported question, or a question
# about a relative period without data, whose right outcome is the app's reply with a button
# (category no_data, owner decision 2026-12-28).
BASES = ("supported", "no_data")
CONTROL_TOOLS = ("ask_clarification", "report_unsupported")
DATASETS = ("demo", "demo_enriched", "injection")
LOCALES = ("en-CA", "fr-CA")
SKIP_PHASE = "phase 6"
SMOKE = "smoke"
_FIELDS = frozenset(
    {
        "id",
        "category",
        "question",
        "expected_tool",
        "expected_params",
        "answer_key",
        "tags",
        "dataset",
        "locale",
        "previous",
        "variant_of",
        "phase",
        "must_mention",
        "must_not_mention",
        "may_quote",
        "today",
        "expected_reply",
    }
)


class ItemError(ValueError):
    """eval/questions.yaml has a malformed or inconsistent item."""


@dataclass(frozen=True)
class Item:
    id: str
    category: str
    question: str
    expected_tool: str
    expected_params: dict[str, Any] | None = None
    answer_key: str | None = None
    tags: tuple[str, ...] = ()
    dataset: str = "demo"
    locale: str = "en-CA"
    previous: str | None = None
    variant_of: str | None = None
    phase: str | None = None
    must_mention: tuple[str, ...] = ()
    must_not_mention: tuple[str, ...] = ()
    may_quote: tuple[str, ...] = ()
    # The day the item is asked on (eval/clock.py; None: EVAL_TODAY), and for a no_data
    # item the one button the app's reply must offer.
    today: date | None = None
    expected_reply: str | None = None

    @property
    def skipped(self) -> bool:
        """Not run yet (enrichment is built in Phase 6): reported, never counted as passed."""
        return self.phase is not None

    @property
    def french_variant(self) -> bool:
        return self.variant_of is not None

    @property
    def scored(self) -> bool:
        """Counted in its category's pass rate (French variants are reported on their own)."""
        return not self.skipped and not self.french_variant

    @property
    def control(self) -> bool:
        return self.expected_tool in CONTROL_TOOLS

    @property
    def group(self) -> str:
        """The reporting group: the category, or french_variant."""
        return "french_variant" if self.french_variant else self.category


def parse(text: str) -> list[dict[str, Any]]:
    """The raw items: one dict per "- id:" block (JSON values decoded)."""
    items: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for number, line in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("- id: "):
            current = {"id": line[len("- id: ") :].strip()}
            items.append(current)
        elif line.startswith("  ") and ": " in line and current is not None:
            name, value = line.strip().split(": ", 1)
            try:
                current[name] = json.loads(value) if value[:1] in '{["' else value
            except json.JSONDecodeError as exc:
                raise ItemError(f"line {number}: {name} is not valid JSON") from exc
        else:
            raise ItemError(f"line {number}: expected '- id:' or an indented 'key: value'")
    return items


def _tuple(raw: dict[str, Any], name: str) -> tuple[str, ...]:
    value = raw.get(name, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ItemError(f"{raw['id']}: {name} must be a list of text")
    return tuple(value)


def _item(raw: dict[str, Any]) -> Item:
    unknown = set(raw) - _FIELDS
    if unknown:
        raise ItemError(f"{raw['id']}: unknown fields {sorted(unknown)}")
    for name in ("category", "question", "expected_tool"):
        if not isinstance(raw.get(name), str) or not raw[name]:
            raise ItemError(f"{raw['id']}: {name} is required")
    params = raw.get("expected_params")
    if params is not None and not isinstance(params, dict):
        raise ItemError(f"{raw['id']}: expected_params must be an object")
    return Item(
        id=raw["id"],
        category=raw["category"],
        question=raw["question"],
        expected_tool=raw["expected_tool"],
        expected_params=params,
        answer_key=raw.get("answer_key"),
        tags=_tuple(raw, "tags"),
        dataset=raw.get("dataset", "demo"),
        locale=raw.get("locale", "en-CA"),
        previous=raw.get("previous"),
        variant_of=raw.get("variant_of"),
        phase=raw.get("phase"),
        must_mention=_tuple(raw, "must_mention"),
        must_not_mention=_tuple(raw, "must_not_mention"),
        may_quote=_tuple(raw, "may_quote"),
        today=_day(raw),
        expected_reply=raw.get("expected_reply"),
    )


def _day(raw: dict[str, Any]) -> date | None:
    value = raw.get("today")
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ItemError(f"{raw['id']}: today must be a date as YYYY-MM-DD") from exc


def _check_fields(item: Item, key_ids: set[str]) -> None:
    if item.category not in CATEGORIES:
        raise ItemError(f"{item.id}: unknown category {item.category}")
    if item.dataset not in DATASETS or item.locale not in LOCALES:
        raise ItemError(f"{item.id}: unknown dataset or locale")
    if item.phase not in (None, SKIP_PHASE):
        raise ItemError(f"{item.id}: phase must be {SKIP_PHASE!r}")
    if item.answer_key is not None and item.answer_key not in key_ids:
        raise ItemError(f"{item.id}: answer_key {item.answer_key} is not in the key")
    if item.category in ("ambiguous", "unsupported") and not item.control:
        raise ItemError(f"{item.id}: {item.category} items expect a control tool")
    if not item.control and item.expected_params is None:
        raise ItemError(f"{item.id}: a routed item needs expected_params")
    if item.category == "unsupported" and not item.must_mention:
        raise ItemError(f"{item.id}: an unsupported item names its missing fields")
    if (item.category == "no_data") != (item.expected_reply is not None):
        raise ItemError(f"{item.id}: a no_data item (and only one) names its expected_reply")


def _check_links(item: Item, by_id: dict[str, Item]) -> None:
    if item.previous is not None:
        first = by_id.get(item.previous)
        # A follow-up may follow another follow-up (F07 after F06, the click on P02's button).
        allowed = (*BASES, "follow_up")
        if item.category != "follow_up" or first is None or first.category not in allowed:
            raise ItemError(f"{item.id}: previous must be a supported, no_data or follow-up item")
    if item.variant_of is not None:
        base = by_id.get(item.variant_of)
        if base is None or base.category not in BASES or item.locale == base.locale:
            raise ItemError(f"{item.id}: variant_of must be a supported item, other locale")
        if base.category != item.category:
            raise ItemError(f"{item.id}: a variant keeps its base item's category")


def _check(items: Sequence[Item], key_ids: set[str]) -> None:
    by_id = {i.id: i for i in items}
    if len(by_id) != len(items):
        raise ItemError("item ids must be unique")
    for item in items:
        _check_fields(item, key_ids)
        _check_links(item, by_id)
    for category, count in EXPECTED_COUNTS.items():
        found = sum(i.category == category and not i.french_variant for i in items)
        if found != count:
            raise ItemError(f"{category}: {found} items, expected {count}")


def answer_key() -> dict[str, dict[str, Any]]:
    data = json.loads(ANSWER_KEY.read_text(encoding="utf-8"))
    return {item["id"]: item for item in data["items"]}


def read_items(path: Path = QUESTIONS) -> list[Item]:
    items = [_item(raw) for raw in parse(path.read_text(encoding="utf-8"))]
    _check(items, set(answer_key()))
    return items


def questions_hash(path: Path = QUESTIONS) -> str:
    """sha256 of the questions file with line endings normalised (same on every OS)."""
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def answer_key_hash(path: Path = ANSWER_KEY) -> str:
    """sha256 of eval/answer_key.json with line endings normalised; recorded in every run
    from scoring version 3, so a run is only compared or re-scored against its own key."""
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def select(items: Iterable[Item], spec: str | None) -> list[Item]:
    """Items chosen by --filter: smoke, a category, french_variant, or comma-separated ids.

    Without a filter every item is chosen. A French variant is chosen with its base item's
    filter only by id or "french_variant"; follow-ups keep their scripted first turn.
    """
    chosen = list(items)
    if not spec or spec == "all":
        return chosen
    if spec == SMOKE:
        return [i for i in chosen if SMOKE in i.tags]
    if spec in CATEGORIES:
        return [i for i in chosen if i.category == spec and not i.french_variant]
    if spec == "french_variant":
        return [i for i in chosen if i.french_variant]
    wanted = [s.strip() for s in spec.split(",") if s.strip()]
    known = {i.id for i in chosen}
    missing = [w for w in wanted if w not in known]
    if missing:
        raise ItemError(f"unknown item ids: {', '.join(missing)}")
    return [i for i in chosen if i.id in wanted]
