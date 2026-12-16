"""What the grounding check reports."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Problem:
    kind: str
    text: str


@dataclass(frozen=True)
class GroundingReport:
    problems: tuple[Problem, ...]

    @property
    def ok(self) -> bool:
        return not self.problems
