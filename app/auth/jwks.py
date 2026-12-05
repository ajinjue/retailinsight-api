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
- The lock is never held during the network call. A request that needs a fetch already in
  progress waits for it at most the JWKS timeout (a fetch still hanging then counts as
  failing); fresh cached keys are served without waiting.
- An unknown kid is 401 only while the keys are fresh and fetching works; while fetching fails
  it may be a newly rotated key, so it gets 503.

PyJWKClient is used only for its HTTP fetch (with the configured timeout); caching and
rate limiting live here because PyJWT's cooldown counts only successful fetches.
"""

from __future__ import annotations

import enum
import logging
import math
import threading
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


class _Next(enum.Enum):
    FETCH = enum.auto()
    WAIT = enum.auto()
    DECIDE = enum.auto()


class JwksKeyCache:
    def __init__(self, jwks_url: str, timeout_s: float) -> None:
        # No network access here: the first fetch happens on the first token.
        self._client = jwt.PyJWKClient(jwks_url, cache_jwk_set=False, timeout=timeout_s)
        self._timeout_s = timeout_s
        self._keys: dict[str, PyJWK] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._last_fetch_failed = False
        self._fetch_done: threading.Event | None = None  # set while a fetch is in progress
        self._lock = threading.Lock()

    def get_key(self, kid: str) -> PyJWK:
        """Return the signing key for kid; 401 if unknown, 503 if the keys cannot be fetched."""
        with self._lock:
            key, step, fetch_done = self._plan(kid, monotonic())
        if key is not None:
            return key
        if step is _Next.FETCH:
            self._refresh()
        elif step is _Next.WAIT and fetch_done is not None:
            fetch_done.wait(self._timeout_s)
        with self._lock:
            # A fetch still hanging after the JWKS timeout counts as failing; one that finished
            # meanwhile is judged by its own result.
            still_hanging = fetch_done is not None and self._fetch_done is fetch_done
            failing = self._last_fetch_failed or still_hanging
            return self._decide(kid, monotonic(), failing=failing)

    def _plan(self, kid: str, now: float) -> tuple[PyJWK | None, _Next, threading.Event | None]:
        """Under the lock: serve a fresh key, or choose to fetch, wait for a fetch, or decide."""
        if self._is_fresh(now) and kid in self._keys:
            return self._keys[kid], _Next.DECIDE, None
        if self._fetch_done is not None:
            return None, _Next.WAIT, self._fetch_done
        if self._attempted_at is None or self._cooldown_left(now) == 0:
            self._attempted_at = now
            self._fetch_done = threading.Event()
            return None, _Next.FETCH, None
        return None, _Next.DECIDE, None

    def _refresh(self) -> None:
        """Fetch outside the lock, then store the result under it and wake any waiters."""
        keys: dict[str, PyJWK] | None = None
        try:
            keys = self._fetch()
        except ServiceUnavailableError:
            keys = None  # already logged; _decide turns it into 503 or a stale key
        finally:
            # Also runs for an unexpected error (which propagates as a 500), so a fetch can never
            # stay "in progress" and block every later refresh.
            with self._lock:
                if keys is not None:
                    self._keys = keys
                    self._fetched_at = monotonic()
                self._last_fetch_failed = keys is None
                done, self._fetch_done = self._fetch_done, None
            if done is not None:
                done.set()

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

    def _fetch(self) -> dict[str, PyJWK]:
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
