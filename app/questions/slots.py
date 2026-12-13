"""How many questions one server instance runs at once (MAX_CONCURRENT_QUESTIONS).

Taking a slot never waits: a question that needs a new run while every slot is busy is
answered 503 before anything is saved or counted.
"""

from __future__ import annotations

import threading


class SlotPool:
    def __init__(self, size: int) -> None:
        if size < 1:
            raise ValueError("a slot pool needs at least one slot")
        self.size = size
        self._free = size
        self._lock = threading.Lock()

    @property
    def in_use(self) -> int:
        with self._lock:
            return self.size - self._free

    def try_acquire(self) -> bool:
        with self._lock:
            if self._free == 0:
                return False
            self._free -= 1
            return True

    def release(self) -> None:
        with self._lock:
            if self._free >= self.size:
                raise RuntimeError("a slot was released twice")
            self._free += 1
