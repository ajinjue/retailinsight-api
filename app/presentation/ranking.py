"""The groups of a grouped or top/bottom result ranked by value (owner decision 2026-12-23):
rank 1 is the highest value and ties share a rank. The explanation call is given the highest
and lowest groups and every group's rank (app/ai/context.py), and app/ai/rank_check.py checks
the ranks an answer names against the same computation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.schemas.analysis import PresentedResult

TOOLS = frozenset({"group_by_dimension", "top_bottom_n"})


@dataclass(frozen=True)
class Group:
    label: str
    value: float


@dataclass(frozen=True)
class Ranking:
    groups: list[Group]  # every listed group with a numeric value
    descending: bool  # the order the result lists (highest first)
    complete: bool  # every group of the result is listed

    def positions(self, label: str, descending: bool) -> range:
        """The positions (1-based) the group can hold in that order, ties included."""
        value = next(g.value for g in self.groups if g.label == label)
        before = sum(1 for g in self.groups if (g.value > value if descending else g.value < value))
        same = sum(1 for g in self.groups if g.value == value)
        return range(before + 1, before + same + 1)

    def holds(self, label: str, kind: str, nth: int | None) -> bool | None:
        """Whether the claim is true (None: it cannot be checked on this result)."""
        top, bottom = self.positions(label, True), self.positions(label, False)
        # Which order the claim counts in, which position it names, and whether the listed
        # groups reach that end of the order.
        if kind in ("high", "nth_high"):
            order, position, seen = top, nth or 1, self.complete or self.descending
        elif kind in ("low", "nth_low"):
            order, position, seen = bottom, nth or 1, self.complete or not self.descending
        elif kind == "last":
            order, position, seen = (bottom if self.descending else top), 1, self.complete
        else:  # "first", "second" ... in the order the result lists
            order, position, seen = (top if self.descending else bottom), nth or 1, True
        return position in order if seen else None


def ranking(result: PresentedResult) -> Ranking | None:
    """The result's groups by display label and value, or None when it has no ranked groups."""
    if result.tool_name not in TOOLS:
        return None
    data: Any = result.data if isinstance(result.data, Mapping) else {}
    rows = [r for r in data.get("rows") or () if isinstance(r, Mapping)]
    table = result.display.table
    if not rows or table is None or "key" not in table.columns:
        return None
    at = table.columns.index("key")
    groups = []
    for row, cells in zip(rows, table.rows, strict=False):
        value = row.get("value")
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        groups.append(Group(cells[at], float(value)))
    if len(groups) < 2 or len({g.label.casefold() for g in groups}) != len(groups):
        return None
    grouping = result.grouping or {}
    if result.tool_name == "top_bottom_n":
        descending = grouping.get("direction") != "bottom"
    else:
        first = next((r for r in rows if r.get("rank") == 1), rows[0])
        value = first.get("value")
        descending = not isinstance(value, int | float) or value >= max(g.value for g in groups)
    total = data.get("groups")
    complete = not isinstance(total, int) or total <= len(groups)
    return Ranking(groups, descending, complete)


def ranking_payload(result: PresentedResult) -> dict[str, Any] | None:
    """For the explanation call: the highest and lowest groups and each group's rank (1 =
    highest value; ties share a rank), as display labels."""
    found = ranking(result)
    if found is None:
        return None
    best = max(g.value for g in found.groups)
    worst = min(g.value for g in found.groups)
    ranks = [
        {"group": g.label, "rank": found.positions(g.label, True).start}
        for g in sorted(found.groups, key=lambda g: (-g.value, g.label))
    ]
    out: dict[str, Any] = {
        "rank_1_is": "the highest value",
        "highest": [g.label for g in found.groups if g.value == best],
        "ranks": ranks,
    }
    if found.complete:
        out["lowest"] = [g.label for g in found.groups if g.value == worst]
    else:
        out["note"] = "not every group is listed: the lowest group overall is not known here"
    return out
