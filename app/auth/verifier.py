"""Verify Supabase access tokens.

Asymmetric tokens (ES256, RS256) are checked against the project's JWKS endpoint through
JwksKeyCache (cached keys, at most one fetch attempt per minute; see app/auth/jwks.py).
HS256 with SUPABASE_JWT_SECRET is accepted only when that variable is set (legacy projects).
Signature, expiry, audience and issuer are always checked.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import jwt
from pydantic import BaseModel

from app.auth.jwks import JwksKeyCache
from app.config import Settings
from app.errors import UnauthorizedError

logger = logging.getLogger(__name__)

AUDIENCE = "authenticated"
ASYMMETRIC_ALGORITHMS = frozenset({"ES256", "RS256"})
REQUIRED_CLAIMS = ["exp", "sub", "aud", "iss"]
LEEWAY_SECONDS = 5


class AuthenticatedUser(BaseModel):
    id: UUID
    email: str | None
    is_anonymous: bool


class TokenVerifier:
    def __init__(self, settings: Settings) -> None:
        self._issuer = settings.jwt_issuer
        self._hs256_secret = settings.supabase_jwt_secret
        self.jwks = JwksKeyCache(settings.jwks_url, settings.jwks_timeout_s)

    def verify(self, token: str) -> AuthenticatedUser:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError as exc:
            raise UnauthorizedError from exc
        algorithm = header.get("alg")
        if not isinstance(algorithm, str):
            # PyJWT checks the types of kid and crit but not alg; a list or object here would
            # otherwise fail the set lookup below with a 500.
            raise UnauthorizedError
        if algorithm in ASYMMETRIC_ALGORITHMS:
            claims = self._decode_asymmetric(token, algorithm, header.get("kid"))
        elif algorithm == "HS256" and self._hs256_secret is not None:
            claims = self._decode(token, self._hs256_secret.get_secret_value(), "HS256")
        else:
            raise UnauthorizedError
        return self._user_from_claims(claims)

    def _decode_asymmetric(self, token: str, algorithm: str, kid: object) -> dict[str, Any]:
        if not isinstance(kid, str) or not kid:
            raise UnauthorizedError
        return self._decode(token, self.jwks.get_key(kid), algorithm)

    def _decode(self, token: str, key: Any, algorithm: str) -> dict[str, Any]:
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[algorithm],
                audience=AUDIENCE,
                issuer=self._issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as exc:  # includes InvalidKeyError (key/algorithm mismatch)
            raise UnauthorizedError from exc
        return claims

    @staticmethod
    def _user_from_claims(claims: dict[str, Any]) -> AuthenticatedUser:
        try:
            user_id = UUID(str(claims["sub"]))
        except ValueError as exc:
            raise UnauthorizedError from exc
        email = claims.get("email")
        return AuthenticatedUser(
            id=user_id,
            email=email if isinstance(email, str) and email else None,
            # Fail closed: only an explicit false makes a registered user; a missing or odd
            # claim gets guest restrictions.
            is_anonymous=claims.get("is_anonymous") is not False,
        )
