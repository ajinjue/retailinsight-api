"""The CurrentUser dependency: every /api route gets a verified user or a 401."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.verifier import AuthenticatedUser, TokenVerifier
from app.errors import UnauthorizedError
from app.observability import set_user_id

_bearer = HTTPBearer(auto_error=False, description="Supabase access token")


def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AuthenticatedUser:
    # Plain def: a JWKS fetch blocks, so FastAPI runs this in its thread pool.
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError
    verifier: TokenVerifier = request.app.state.token_verifier
    user = verifier.verify(credentials.credentials)
    set_user_id(str(user.id))
    return user


CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]
