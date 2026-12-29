"""Supabase JWKS signing keys, cached, with rate-limited fetch attempts.

- The key set is cached for JWKS_CACHE_SECONDS after a successful fetch.
- The endpoint is called at most once per JWKS_UNKNOWN_KID_COOLDOWN_SECONDS, counting every
  attempt, successful or not. Tokens with random key ids, an expired cache during an outage,
  or a broken endpoint therefore cannot make every request call Supabase or wait on it.
- A successful fetch replaces the set, so a key Supabase revoked stops working within
  JWKS_CACHE_SECONDS while the endpoint works.
- While refreshing fails, the last good set is still served for up to JWKS_STALE_GRACE_SECONDS
  after its cache lifetime ends; after that, or for a key id it does not hold, the answer is
  503 with Retry-After set to the next allowed attempt.
- The lock is never held during the network call. The fetch runs in a background thread, and
  every request that needs it (the one that started it included) waits at most the JWKS
  timeout: a fetch still running then counts as failing, and its result is stored whenever it
  finishes. urllib's timeout covers each socket operation, not the whole fetch (opener and
  TLS setup, proxy lookup, DNS, a server trickling bytes), so this wait is what bounds the
  request (TD-017). Fresh cached keys are served without waiting.
- An unknown kid is 401 only while the keys are fresh and fetching works; while fetching fails
  it may be a newly rotated key, so it gets 503.
- A fetch that never finishes (getaddrinfo has no timeout; a server can trickle a body) is
  abandoned once the cooldown has passed, and a new fetch starts (TD-036). Each fetch has a
  generation: only the current one stores its result, so an abandoned fetch that finishes late
  changes nothing (keys, fetch time or failed flag). At most MAX_ABANDONED_FETCHES abandoned
  threads may be alive; at that cap no new fetch starts and requests are decided as failing
  (the last good keys within their grace, else 503).

PyJWKClient is used only for its HTTP fetch (with the configured timeout); caching and
rate limiting live here because PyJWT's cooldown counts only successful fetches. It gets one
TLS context per process, built when the cache is constructed (so when the app is created):
by default urllib builds a new one, loading the OS certificate store, on every fetch
(0.14-0.25 s on Windows runners, sometimes more on a cold runner; 0.001 s on Linux; TD-017).
Building it is local work (no network call), so startup still contacts no external service,
and no request pays for it inside its JWKS wait. A certificate store that cannot be loaded
fails app creation (fail closed and fast) instead of answering 503 on every request.
"""

from __future__ import annotations

import contextvars
import enum
import functools
import logging
import math
import ssl
import threading
from dataclasses import dataclass, field
from time import monotonic

import jwt
from jwt import PyJWK, PyJWKSet

from app.config import (
    JWKS_CACHE_SECONDS,
    JWKS_STALE_GRACE_SECONDS,
    JWKS_UNKNOWN_KID_COOLDOWN_SECONDS,
)
from app.errors import ServiceUnavailableError, UnauthorizedError

logger = logging.getLogger(__name__)

# Abandoned fetch threads still alive (each blocked on the network) before no new fetch starts.
MAX_ABANDONED_FETCHES = 2


class _Next(enum.Enum):
    FETCH = enum.auto()
    WAIT = enum.auto()
    DECIDE = enum.auto()
    BUSY = enum.auto()  # hung fetches at the abandon cap: decide as failing


@functools.cache
def _tls_context() -> ssl.SSLContext:
    """One default TLS context per process (thread-safe to share between fetches).

    create_default_context keeps certificate and host-name verification (CERT_REQUIRED,
    check_hostname) on.
    """
    return ssl.create_default_context()


@dataclass(eq=False)
class _Fetch:
    """One fetch in progress; done is set when it has finished (with any result)."""

    generation: int
    started_at: float
    done: threading.Event = field(default_factory=threading.Event)


class JwksKeyCache:
    def __init__(self, jwks_url: str, timeout_s: float) -> None:
        # No network access here: the first fetch happens on the first token. The TLS context
        # (certificate store load, local only) is built now, not inside a request's wait.
        self._client = jwt.PyJWKClient(
            jwks_url, cache_jwk_set=False, timeout=timeout_s, ssl_context=_tls_context()
        )
        self._timeout_s = timeout_s
        self._keys: dict[str, PyJWK] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._last_fetch_failed = False
        self._fetch: _Fetch | None = None  # set while the current fetch is in progress
        self._generation = 0  # the current fetch's; a fetch of an older one was abandoned
        self._abandoned = 0  # abandoned fetch threads still running
        self._lock = threading.Lock()

    @property
    def timeout_s(self) -> float:
        """The most any request waits for the key set, from start to finish."""
        return self._timeout_s

    @property
    def socket_timeout_s(self) -> float:
        """urllib's timeout for each socket operation of a fetch (connect, send, each read)."""
        timeout: float = self._client.timeout
        return timeout

    def get_key(self, kid: str) -> PyJWK:
        """Return the signing key for kid; 401 if unknown, 503 if the keys cannot be fetched."""
        with self._lock:
            key, step, fetch = self._plan(kid, monotonic())
        if key is not None:
            return key
        if step is _Next.FETCH and fetch is not None:
            self._start_fetch(fetch)
        if fetch is not None:
            fetch.done.wait(self._timeout_s)
        with self._lock:
            # A fetch still running after the JWKS timeout counts as failing; one that finished
            # meanwhile is judged by its own result.
            # An abandoned fetch counts as failing too: its result is never stored.
            still_running = fetch is not None and (
                self._fetch is fetch or fetch.generation != self._generation
            )
            failing = self._last_fetch_failed or still_running or step is _Next.BUSY
            return self._decide(kid, monotonic(), failing=failing)

    def _start_fetch(self, fetch: _Fetch) -> None:
        # copy_context: the fetch's log lines keep this request's id.
        worker = threading.Thread(
            target=contextvars.copy_context().run,
            args=(self._refresh, fetch),
            name="jwks-fetch",
            daemon=True,
        )
        try:
            worker.start()
        except RuntimeError:
            # No thread (for example at the process's thread limit): end this fetch as failed,
            # so it cannot stay "in progress" and block every later refresh.
            logger.exception("JWKS fetch thread could not start")
            with self._lock:
                if fetch.generation == self._generation:
                    self._last_fetch_failed = True
                if self._fetch is fetch:
                    self._fetch = None
            fetch.done.set()

    def _plan(self, kid: str, now: float) -> tuple[PyJWK | None, _Next, _Fetch | None]:
        """Under the lock: serve a fresh key, or choose to fetch, wait for a fetch, or decide."""
        if self._is_fresh(now) and kid in self._keys:
            return self._keys[kid], _Next.DECIDE, None
        if self._fetch is not None:
            if now - self._fetch.started_at < JWKS_UNKNOWN_KID_COOLDOWN_SECONDS:
                return None, _Next.WAIT, self._fetch
            if self._abandoned >= MAX_ABANDONED_FETCHES:
                return None, _Next.BUSY, None
            # Hung past the cooldown: abandon it (its late result is ignored) and fetch again.
            logger.warning("JWKS fetch abandoned after the cooldown")
            self._abandoned += 1
            self._fetch = None
        if self._attempted_at is None or self._cooldown_left(now) == 0:
            self._attempted_at = now
            self._generation += 1
            self._fetch = _Fetch(self._generation, now)
            return None, _Next.FETCH, self._fetch
        return None, _Next.DECIDE, None

    def _refresh(self, fetch: _Fetch) -> None:
        """In the fetch thread: fetch, store the result under the lock, wake every waiter."""
        keys: dict[str, PyJWK] | None = None
        try:
            keys = self._fetch_keys()
        except ServiceUnavailableError:
            keys = None  # already logged; _decide turns it into 503 or a stale key
        except Exception:
            # Nobody else sees this thread's exceptions: log it (with the request id) and let
            # the waiting requests answer 503 like any other failed fetch.
            logger.exception("JWKS fetch failed unexpectedly")
        finally:
            # Always runs, so a fetch can never stay "in progress" and block every later one.
            with self._lock:
                if fetch.generation != self._generation:
                    # Abandoned (TD-036): a late result changes nothing.
                    self._abandoned -= 1
                else:
                    if keys is not None:
                        self._keys = keys
                        self._fetched_at = monotonic()
                    self._last_fetch_failed = keys is None
                if self._fetch is fetch:
                    self._fetch = None
            fetch.done.set()

    def _decide(self, kid: str, now: float, *, failing: bool) -> PyJWK:
        """Under the lock, after any fetch: the key, 401 (unknown kid) or 503 (cannot check).

        An unknown kid is 401 only when the keys are fresh and fetching works; while fetching
        fails it may be a newly rotated key, so the answer is 503 (retry), not "sign in again".
        """
        usable = self._is_fresh(now) or (failing and self._within_grace(now))
        if usable and kid in self._keys:
            return self._keys[kid]
        if self._is_fresh(now) and not failing:
            raise UnauthorizedError
        retry_after = max(1, math.ceil(self._cooldown_left(now)))
        raise ServiceUnavailableError(
            retry_after=retry_after, headers={"Retry-After": str(retry_after)}
        )

    def _is_fresh(self, now: float) -> bool:
        return self._fetched_at is not None and now - self._fetched_at < JWKS_CACHE_SECONDS

    def _within_grace(self, now: float) -> bool:
        return (
            self._fetched_at is not None
            and now - self._fetched_at < JWKS_CACHE_SECONDS + JWKS_STALE_GRACE_SECONDS
        )

    def _cooldown_left(self, now: float) -> float:
        if self._attempted_at is None:
            return 0.0
        # Subtract the elapsed time from the cooldown: (attempted_at + 60) - now can come out a
        # hair above 60 when the clock has not moved, and Retry-After would round up to 61.
        return max(0.0, JWKS_UNKNOWN_KID_COOLDOWN_SECONDS - (now - self._attempted_at))

    def _fetch_keys(self) -> dict[str, PyJWK]:
        try:
            key_set = PyJWKSet.from_dict(self._client.fetch_data())
        except (jwt.PyJWKClientConnectionError, OSError) as exc:
            # OSError: PyJWT does not wrap a reset or TLS error while the body is being read.
            logger.warning("JWKS endpoint unreachable or too slow")
            raise ServiceUnavailableError from exc
        except (jwt.PyJWKClientError, jwt.PyJWKSetError, ValueError) as exc:
            # Not JSON, not an object, or no usable keys (for example a proxy error page).
            logger.warning("JWKS endpoint returned an unusable key set: %s", type(exc).__name__)
            raise ServiceUnavailableError from exc
        keys = {
            key.key_id: key
            for key in key_set.keys
            if key.key_id and key.public_key_use in ("sig", None)
        }
        if not keys:
            # A set with no signing key with a kid is as unusable as no set: keep the last good one.
            logger.warning("JWKS endpoint returned no usable signing keys")
            raise ServiceUnavailableError
        return keys
