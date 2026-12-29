"""Caps request bodies before FastAPI reads them: POST /api/datasets (the multipart upload),
POST /api/datasets/{id}/analyze, PATCH /api/datasets/{id}/columns, PUT /api/runs/{id}/feedback,
the conversation routes (POST, and PATCH for a rename) and the insight routes (POST and
PATCH /api/insights): JSON bodies, parsed before the token is verified.

A request without a bearer token is refused with 401 before its body is read. For the upload
(the largest body) the token itself is verified first too (security review step 7.4, B-L5), in
a worker thread because verifying can wait on a JWKS fetch: a bad token gets the route's own
401, an unreachable key set its 503, and no body is read. The token is never logged. A guest
gets the route's 403 and a user over the request limit its 429 before the body is read too
(the route's limit then takes no second token). A request with more than one Authorization
header is refused: the middleware and the route would otherwise read different ones.

A Content-Length above the limit is refused at once; a chunked body is counted while it
streams and stops as soon as it passes the limit. Either way the client gets a 413 in the
Appendix C shape, and no oversized body is spooled or reaches the endpoint. Per-type limits
(CSV vs XLSX) are checked later by app/ingestion/validate.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import anyio
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth.verifier import TokenVerifier
from app.errors import AppError, GuestNotAllowedError, UnauthorizedError, error_response
from app.ratelimit import LIMIT_TAKEN, RateLimits

MULTIPART_OVERHEAD = 1024 * 1024
TOO_LARGE_MESSAGE = "The file is too large."
REQUEST_TOO_LARGE_MESSAGE = "The request is too large."


class _BodyTooLargeError(Exception):
    pass


@dataclass(frozen=True)
class TokenGate:
    """What the upload middleware checks before the body: the token and the request limit."""

    verifier: TokenVerifier
    limits: RateLimits


class UploadSizeLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        path: str | re.Pattern[str],
        max_bytes: int,
        message: str = TOO_LARGE_MESSAGE,
        methods: frozenset[str] = frozenset({"POST"}),
        gate: TokenGate | None = None,
    ) -> None:
        self.app = app
        self.path = path
        self.max_bytes = max_bytes
        self.message = message
        self.methods = methods
        self.gate = gate  # set: token, guest flag and request limit before the body is read

    def _applies(self, scope: Scope) -> bool:
        if scope["type"] != "http" or scope.get("method") not in self.methods:
            return False
        path: str = scope.get("path", "").rstrip("/")
        if isinstance(self.path, re.Pattern):
            return self.path.fullmatch(path) is not None
        return path == self.path

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = error_response(413, "file_too_large", self.message)
        await response(scope, receive, send)

    def _declared_too_large(self, scope: Scope) -> bool:
        length = dict(scope.get("headers", [])).get(b"content-length")
        return length is not None and (not length.isdigit() or int(length) > self.max_bytes)

    @staticmethod
    def _has_bearer(scope: Scope) -> bool:
        value = dict(scope.get("headers", [])).get(b"authorization", b"")
        return value[:7].lower() == b"bearer " and len(value) > 7

    async def _refused_token(self, scope: Scope) -> AppError | None:
        """The route's refusal, decided before the body is read: 401 or 503 (the token), 403
        (a guest) or 429 (the request limit); None when the request may go on."""
        if self.gate is None:
            return None
        values = [v for k, v in scope.get("headers", []) if k.lower() == b"authorization"]
        if len(values) != 1:
            return UnauthorizedError()
        token = values[0][7:].decode("latin-1").strip()
        try:
            user = await anyio.to_thread.run_sync(self.gate.verifier.verify, token)
            if user.is_anonymous:
                return GuestNotAllowedError()
            self.gate.limits.check(user, "general")
            scope.setdefault("state", {})[LIMIT_TAKEN] = True
        except AppError as exc:
            return exc
        return None

    async def _unauthorized(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = error_response(
            401, "unauthorized", UnauthorizedError.message, headers={"WWW-Authenticate": "Bearer"}
        )
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._applies(scope):
            await self.app(scope, receive, send)
        elif not self._has_bearer(scope):
            # The body is parsed before the token is verified, so a request without one is
            # refused before any of its body is read (the token itself is still
            # verified by the route).
            await self._unauthorized(scope, receive, send)
        elif (refused := await self._refused_token(scope)) is not None:
            response = error_response(
                refused.status_code,
                refused.code,
                refused.message,
                retry_after=refused.retry_after,
                headers=refused.headers,
            )
            await response(scope, receive, send)
        elif self._declared_too_large(scope):
            await self._reject(scope, receive, send)
        else:
            await self._limited(scope, receive, send)

    async def _limited(self, scope: Scope, receive: Receive, send: Send) -> None:
        received = 0
        exceeded = False
        started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    exceeded = True
                    raise _BodyTooLargeError
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if exceeded:  # whatever the app answered after the overflow is replaced
                if not started:
                    started = True
                    await self._reject(scope, receive, send)
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except _BodyTooLargeError:
            if not started:
                started = True
                await self._reject(scope, receive, send)
