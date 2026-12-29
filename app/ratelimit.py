"""Per-user request limits for /api (TD-019, security review step 7.4 B-M3).

Two token buckets per verified user, held in this process's memory:

- every /api request takes a token from the user's general bucket;
- routes that create rows (POST analyze, POST conversations, PUT feedback, POST insights) also
  take one from a stricter write bucket.

Guests get smaller buckets. A refused request is a 429 "rate_limited" in the Appendix C shape,
with Retry-After set to the seconds until a token is free. The website's busiest page load makes
about 5 /api requests, so three page loads in a row (about 20 within seconds) fit in every burst.

Per instance: each server process keeps its own buckets. One instance runs today (Render); review
these numbers before the API runs on more than one (docs/tech-debt.md TD-019).

The daily caps on rows (analysis runs and conversations created per UTC day) are counted from the
database instead (app/db/repositories/daily_rows.py), so they hold across instances and restarts.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import Annotated

from fastapi import Depends, Request

from app.auth import get_current_user
from app.auth.verifier import AuthenticatedUser
from app.config import Settings
from app.errors import RateLimitedError

logger = logging.getLogger(__name__)

# Idle buckets (refilled to full) are dropped once this many users are tracked.
PRUNE_ABOVE = 10_000


@dataclass(frozen=True)
class Bucket:
    burst: int
    per_minute: int

    @property
    def per_second(self) -> float:
        return self.per_minute / 60.0


class TokenBuckets:
    """Thread-safe token buckets keyed by user id."""

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._state: dict[tuple[str, str], tuple[float, float]] = {}  # key -> (tokens, at)

    def take(self, key: tuple[str, str], bucket: Bucket) -> int | None:
        """Take one token; None when taken, else the whole seconds until one is free."""
        now = self._clock()
        with self._lock:
            tokens, at = self._state.get(key, (float(bucket.burst), now))
            tokens = min(float(bucket.burst), tokens + (now - at) * bucket.per_second)
            if tokens >= 1.0:
                self._state[key] = (tokens - 1.0, now)
                if len(self._state) > PRUNE_ABOVE:
                    self._prune(now, bucket)
                return None
            self._state[key] = (tokens, now)
            return max(1, math.ceil((1.0 - tokens) / bucket.per_second))

    def _prune(self, now: float, bucket: Bucket) -> None:
        full_after = bucket.burst / bucket.per_second
        self._state = {k: v for k, v in self._state.items() if now - v[1] < full_after}


class RateLimits:
    """The app's buckets and their sizes, from the settings."""

    def __init__(self, settings: Settings, clock: Callable[[], float] = monotonic) -> None:
        s = settings
        self.buckets = TokenBuckets(clock)
        self.general = {
            False: Bucket(s.rate_limit_burst, s.rate_limit_per_minute),
            True: Bucket(s.rate_limit_guest_burst, s.rate_limit_guest_per_minute),
        }
        self.writes = {
            False: Bucket(s.write_limit_burst, s.write_limit_per_minute),
            True: Bucket(s.write_limit_guest_burst, s.write_limit_guest_per_minute),
        }

    def check(self, user: AuthenticatedUser, kind: str) -> None:
        sizes = self.writes if kind == "write" else self.general
        wait = self.buckets.take((kind, str(user.id)), sizes[user.is_anonymous])
        if wait is not None:
            # No ids or text: the request log line already carries the hashed user id.
            logger.warning(
                "request rate limited",
                extra={"fields": {"limit": kind, "guest": user.is_anonymous}},
            )
            raise RateLimitedError(retry_after=wait)


def limit_requests(
    request: Request, user: Annotated[AuthenticatedUser, Depends(get_current_user)]
) -> None:
    """Every /api request: the user's general bucket (after the token is verified)."""
    limits: RateLimits = request.app.state.rate_limits
    limits.check(user, "general")


def limit_writes(
    request: Request, user: Annotated[AuthenticatedUser, Depends(get_current_user)]
) -> None:
    """Routes that create rows: the user's stricter write bucket too."""
    limits: RateLimits = request.app.state.rate_limits
    limits.check(user, "write")
