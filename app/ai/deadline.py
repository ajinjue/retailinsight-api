"""One deadline per question (TD-041): every Claude call and retry wait must fit inside it.

The deadline starts when the question is claimed (saved as pending), not when the worker
thread starts, so time spent waiting for a slot or loading data counts too. Cloud Run stops a
request at 120 s (PRD 14); the default budget is QUESTION_DEADLINE_S = 100 s.

The clock and sleep are injectable so tests can simulate a slow API without waiting.
"""

from __future__ import annotations

import time
from collections.abc import Callable


class Deadline:
    def __init__(
        self,
        budget_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if budget_s <= 0:
            raise ValueError("a deadline needs a positive budget")
        self._clock = clock
        self._sleep = sleep
        self.budget_s = budget_s
        self.started = clock()

    def elapsed(self) -> float:
        return self._clock() - self.started

    def remaining(self) -> float:
        return max(0.0, self.budget_s - self.elapsed())

    def expired(self) -> bool:
        return self.remaining() <= 0

    def sleep(self, seconds: float) -> None:
        """Wait, but never past the deadline."""
        wait = min(seconds, self.remaining())
        if wait > 0:
            self._sleep(wait)
