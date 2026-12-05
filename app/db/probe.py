"""The /health/db check: a short-lived connection, outside the shared pool (TD-018).

/health/db needs no authentication (the keep-alive job calls it), so a flood of requests must
not hold the pool that /api routes use, nor the shared thread pool. The limits:

- Each check opens its own connection with short connect, TCP and statement timeouts, and
  closes it. It runs on the probe's own thread limiter, never queued behind /api traffic.
- Single flight: while one check runs, other requests get the last result at once (if it is
  recent) instead of starting another connection; with no recent result they get "unavailable".
- A result is reused for DB_HEALTH_CACHE_SECONDS, so a flood makes at most one connection per
  interval.

The request waits at most DB_HEALTH_TIMEOUT_S; a check still running after that is abandoned to
finish in the background and still counts as the one in flight. A check that never started (the
request was cancelled first) or that outlives every timeout no longer blocks new checks.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable
from time import monotonic

import anyio
import psycopg

from app.config import Settings

logger = logging.getLogger(__name__)

DB_HEALTH_CACHE_SECONDS = 5.0


class DatabaseProbe:
    def __init__(self, settings: Settings, clock: Callable[[], float] = monotonic) -> None:
        self._settings = settings
        self._clock = clock
        self._lock = threading.Lock()
        self._in_flight_since: float | None = None
        self._started = False
        self._last: tuple[float, bool] | None = None  # (checked at, healthy)
        self._limiter: anyio.CapacityLimiter | None = None  # made inside the event loop
        # libpq takes whole seconds (and treats values below 2 as 2).
        self._connect_timeout_s = max(2, math.ceil(settings.db_health_timeout_s))
        # Beyond this an in-flight check is treated as dead (two addresses plus a TCP timeout).
        self._max_in_flight_s = 3 * self._connect_timeout_s + settings.db_health_timeout_s

    async def is_healthy(self) -> bool:
        now = self._clock()
        with self._lock:
            last = self._last
            if last is not None and now - last[0] < DB_HEALTH_CACHE_SECONDS:
                return last[1]
            since = self._in_flight_since
            if since is not None and now - since < self._max_in_flight_s:
                max_age = DB_HEALTH_CACHE_SECONDS + self._settings.db_health_timeout_s
                return last is not None and last[1] and now - last[0] < max_age
            self._in_flight_since = now
            self._started = False
        if self._limiter is None:
            # Two tokens: a just-finished abandoned check may still hold one briefly.
            self._limiter = anyio.CapacityLimiter(2)
        healthy = False
        try:
            with anyio.move_on_after(self._settings.db_health_timeout_s) as scope:
                healthy = await anyio.to_thread.run_sync(
                    self._check_and_record, abandon_on_cancel=True, limiter=self._limiter
                )
        finally:
            with self._lock:
                if not self._started:  # cancelled before the thread ran: nothing is in flight
                    self._in_flight_since = None
        if scope.cancelled_caught:
            logger.warning("database health check timed out")
        return healthy

    def _check_and_record(self) -> bool:
        with self._lock:
            self._started = True
        healthy = False
        try:
            healthy = self._check()
        finally:
            with self._lock:
                self._last = (self._clock(), healthy)
                self._in_flight_since = None
        return healthy

    def _check(self) -> bool:
        s = self._settings
        timeout_ms = str(int(s.db_health_timeout_s * 1000))
        try:
            with psycopg.connect(
                s.database_url.get_secret_value(),
                connect_timeout=self._connect_timeout_s,
                # A peer that stops answering after connect fails within seconds, not minutes
                # (tcp_user_timeout is Linux-only; libpq ignores what a platform lacks).
                tcp_user_timeout=self._connect_timeout_s * 1000,
                keepalives=1,
                keepalives_idle=1,
                keepalives_interval=1,
                keepalives_count=2,
                prepare_threshold=None,
                autocommit=False,
            ) as conn:
                # Transaction-local: the transaction pooler shares server sessions.
                conn.execute("select set_config('statement_timeout', %s, true)", (timeout_ms,))
                conn.execute("select 1").fetchone()
        except psycopg.Error as exc:
            logger.warning("database health check error: %s", type(exc).__name__)
            return False
        return True
