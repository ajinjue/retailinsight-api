"""Supabase JWKS signing keys, cached, with rate-limited fetch attempts.

- The key set is cached for JWKS_CACHE_SECONDS after a successful fetch.
- The endpoint is called at most once per JWKS_UNKNOWN_KID_COOLDOWN_SECONDS, counting every
  attempt, successful or not. Tokens with random key ids, an expired cache during an outage,
  or a broken endpoint therefore cannot make every request call Supabase or wait on it.
- Keys are never served past the cache lifetime, so a key Supabase revoked stops working
  within JWKS_CACHE_SECONDS.

PyJWKClient is used only for its HTTP fetch (with the configured timeout); caching and
rate limiting live here because PyJWT's cooldown counts only successful fetches.
"""

from __future__ import annotations

import logging
import threading
from time import monotonic

import jwt
from jwt import PyJWK, PyJWKSet

from app.config import JWKS_CACHE_SECONDS, JWKS_UNKNOWN_KID_COOLDOWN_SECONDS
from app.errors import ServiceUnavailableError, UnauthorizedError

logger = logging.getLogger(__name__)


class JwksKeyCache:
    def __init__(self, jwks_url: str, timeout_s: float) -> None:
        # No network access here: the first fetch happens on the first token.
        self._client = jwt.PyJWKClient(jwks_url, cache_jwk_set=False, timeout=timeout_s)
        self._keys: dict[str, PyJWK] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._lock = threading.Lock()

    def get_key(self, kid: str) -> PyJWK:
        """Return the signing key for kid; 401 if unknown, 503 if the keys cannot be fetched."""
        with self._lock:
            now = monotonic()
            fresh = self._fetched_at is not None and now - self._fetched_at < JWKS_CACHE_SECONDS
            if fresh and kid in self._keys:
                return self._keys[kid]
            may_fetch = (
                self._attempted_at is None
                or now - self._attempted_at >= JWKS_UNKNOWN_KID_COOLDOWN_SECONDS
            )
            if may_fetch:
                self._attempted_at = now
                self._keys = self._fetch()
                self._fetched_at = now
                fresh = True
            if not fresh:
                # Cache expired and the last attempt (which failed) was too recent to retry.
                raise ServiceUnavailableError
            if kid not in self._keys:
                raise UnauthorizedError
            return self._keys[kid]

    def _fetch(self) -> dict[str, PyJWK]:
        try:
            key_set = PyJWKSet.from_dict(self._client.fetch_data())
        except jwt.PyJWKClientConnectionError as exc:
            logger.warning("JWKS endpoint unreachable or too slow")
            raise ServiceUnavailableError from exc
        except (jwt.PyJWKClientError, jwt.PyJWKSetError, ValueError) as exc:
            # Not JSON, not an object, or no usable keys (for example a proxy error page).
            logger.warning("JWKS endpoint returned an unusable key set: %s", type(exc).__name__)
            raise ServiceUnavailableError from exc
        return {
            key.key_id: key
            for key in key_set.keys
            if key.key_id and key.public_key_use in ("sig", None)
        }
