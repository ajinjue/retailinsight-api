"""Request IDs, structured JSON logging and the per-request middleware.

Logs carry the request id, route template, status, duration and a hashed user id; never
question text, comments, file contents, tokens or keys. Logged exceptions keep their type, SQLSTATE
and traceback frames but never their message text, which can carry data values (TD-014).
Code that runs for a request adds a fixed app value to that request's one INFO line with
note_request (TD-097). Each line has "level" (Python's name) and "severity" (the name Google
Cloud Logging reads).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import sys
import threading
import time
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from types import TracebackType
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "X-Request-ID"
_request_id: ContextVar[str] = ContextVar("request_id", default="")
# Notes a request may add to its line (TD-097), each a fixed app value such as a tool name:
# never question text, column names or data values, and never one of the line's own fields.
NOTE_NAMES = frozenset({"app_answer"})
_NOTE_VALUE = re.compile(r"[a-z][a-z0-9_]{0,63}")


class _RequestState:
    """A mutable holder: sync dependencies and question jobs run in threads with a copied
    context, so a plain ContextVar.set() there would not reach the middleware, but a mutation
    of this object does. Once the request's line is written, later notes are refused."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.user_hash: str | None = None
        self.notes: dict[str, str] = {}
        self.written = False


_request_state: ContextVar[_RequestState | None] = ContextVar("request_state", default=None)

logger = logging.getLogger("app.request")


def new_request_id() -> str:
    return f"req_{secrets.token_hex(8)}"


def current_request_id() -> str:
    return _request_id.get() or "req_none"


def set_user_id(user_id: str) -> None:
    """Record a short, one-way hash of the verified user id for this request's log line."""
    state = _request_state.get()
    if state is not None:
        state.user_hash = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:12]


def note_request(name: str, value: str) -> bool:
    """Add a fixed app value to this request's log line. False when there is no request, or
    its line is already written (a question job that outlived its request): the caller logs
    the value itself. ValueError for a name outside NOTE_NAMES or a value that is not a short
    lowercase identifier, so no user text or data value can reach the line."""
    if name not in NOTE_NAMES:
        raise ValueError(f"{name!r} is not a request note")
    if not _NOTE_VALUE.fullmatch(value):
        raise ValueError("the note is not a fixed app value")
    state = _request_state.get()
    if state is None:
        return False
    with state.lock:
        if state.written:
            return False
        state.notes[name] = value
        return True


_CAUSE_SEPARATOR = "\n\nThe above exception was the direct cause of the following exception:\n\n"
_CONTEXT_SEPARATOR = "\n\nDuring handling of the above exception, another exception occurred:\n\n"


def _describe_exception(exc: BaseException) -> str:
    """The exception's type plus schema-level database diagnostics, never its message.

    Messages and psycopg's DETAIL can quote data (for example "Key (email)=(...) already
    exists"; later pandas errors quote cell values). The SQLSTATE and constraint name are
    schema identifiers, so they are kept for diagnosis.
    """
    exc_type = type(exc)
    parts = [f"{exc_type.__module__}.{exc_type.__qualname__}: [message removed]"]
    sqlstate = getattr(exc, "sqlstate", None)
    if isinstance(sqlstate, str):
        parts.append(f"sqlstate={sqlstate}")
    constraint = getattr(getattr(exc, "diag", None), "constraint_name", None)
    if isinstance(constraint, str):
        parts.append(f"constraint={constraint}")
    return " ".join(parts)


_GROUP_MAX_DEPTH = 3
_GROUP_MAX_MEMBERS = 10


def _group_members(group: BaseExceptionGroup[BaseException], depth: int) -> str:
    """The members of an exception group, scrubbed and indented (bounded depth and count)."""
    if depth >= _GROUP_MAX_DEPTH:
        return "\n  (nested exception groups omitted)"
    lines: list[str] = []
    members = group.exceptions
    for index, member in enumerate(members[:_GROUP_MAX_MEMBERS], start=1):
        body = scrubbed_traceback(member, _depth=depth + 1).replace("\n", "\n    ")
        lines.append(f"\n  +-- member {index}:\n    {body}")
    if len(members) > _GROUP_MAX_MEMBERS:
        lines.append(f"\n  (+{len(members) - _GROUP_MAX_MEMBERS} more members)")
    return "".join(lines)


def scrubbed_traceback(exc: BaseException, *, _depth: int = 0) -> str:
    """A traceback like the standard one, with every exception message in the chain removed.

    Frames show file, line, function and source line (code, not data); exception notes are
    left out because they can carry data too. Exception-group members are shown the same way.
    """
    chain: list[tuple[BaseException, str]] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    separator = ""
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append((current, separator))
        if current.__cause__ is not None:
            current, separator = current.__cause__, _CAUSE_SEPARATOR
        elif current.__context__ is not None and not current.__suppress_context__:
            current, separator = current.__context__, _CONTEXT_SEPARATOR
        else:
            current = None
    text = ""
    for item, separator in reversed(chain):
        frames = "".join(traceback.format_tb(item.__traceback__))
        block = _describe_exception(item)
        if frames:
            block = f"Traceback (most recent call last):\n{frames}{block}"
        if isinstance(item, BaseExceptionGroup):
            block += _group_members(item, _depth)
        # Each separator was recorded with the earlier exception, so it follows that block.
        text = f"{text}{block}{separator}"
    return text


def _scrubbed_message(record: logging.LogRecord) -> str:
    """The record's message, with any exception passed as an argument reduced to its type.

    Covers calls like logger.warning("failed: %s", exc), including third-party loggers
    (psycopg_pool logs connection errors this way). stack_info is never written.
    """
    args = record.args
    if isinstance(args, tuple) and any(isinstance(a, BaseException) for a in args):
        safe = tuple(_describe_exception(a) if isinstance(a, BaseException) else a for a in args)
        return str(record.msg) % safe
    if isinstance(args, dict) and any(isinstance(a, BaseException) for a in args.values()):
        safe_map = {
            k: _describe_exception(v) if isinstance(v, BaseException) else v
            for k, v in args.items()
        }
        return str(record.msg) % safe_map
    return record.getMessage()


# Google Cloud Logging reads a JSON line's "severity", not "level": without it every line is
# stored as DEFAULT and a severity>=WARNING filter misses the API's own warnings and errors.
# Only names Google accepts; a custom level maps down to the nearest standard one.
_SEVERITIES = (
    (logging.CRITICAL, "CRITICAL"),
    (logging.ERROR, "ERROR"),
    (logging.WARNING, "WARNING"),
    (logging.INFO, "INFO"),
    (logging.DEBUG, "DEBUG"),
)


def cloud_severity(levelno: int) -> str:
    """The Google Cloud Logging severity for a Python log level number."""
    for threshold, name in _SEVERITIES:
        if levelno >= threshold:
            return name
    return "DEFAULT"


class JsonFormatter(logging.Formatter):
    def formatException(  # noqa: N802 - overrides logging.Formatter
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        exc = ei[1]
        return scrubbed_traceback(exc) if exc is not None else ""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "severity": cloud_severity(record.levelno),
            "logger": record.name,
            "message": _scrubbed_message(record),
        }
        request_id = _request_id.get()
        if request_id:
            entry["request_id"] = request_id
        if record.exc_info:
            entry["exc_info"] = self.formatException(record.exc_info)
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            _add_fields(entry, fields)
        return json.dumps(entry, default=str, sort_keys=True)


# The line's own keys (TD-099): a log call's field never replaces them, so a field cannot hide
# or fake the request id, level, severity or time that support and log filters rely on.
LINE_KEYS = frozenset({"ts", "level", "severity", "logger", "message", "request_id", "exc_info"})
CLASH_PREFIX = "field_"


def _add_fields(entry: dict[str, Any], fields: dict[Any, Any]) -> None:
    """Add a log call's fields to the line. A field named like one of the line's own keys is
    kept under CLASH_PREFIX + its name (prefixed again until the name is free), even when the
    line has no such key (a request_id field must never pass for the request id). Two keys
    with the same text (1 and "1") are both kept the same way."""
    clashing: list[tuple[str, Any]] = []
    for key, value in fields.items():
        name = str(key)
        if name in LINE_KEYS or name in entry:
            clashing.append((name, value))
        else:
            entry[name] = value
    for name, value in clashing:
        renamed = CLASH_PREFIX + name
        while renamed in entry or renamed in LINE_KEYS:
            renamed = CLASH_PREFIX + renamed
        entry[renamed] = value


class _JsonStdoutHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Marker type so configure_logging replaces only its own handler."""


def configure_logging(level: str) -> None:
    """Send every log record to stdout as one JSON line. Safe to call more than once."""
    handler = _JsonStdoutHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    for existing in [h for h in root.handlers if isinstance(h, _JsonStdoutHandler)]:
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("app").setLevel(level)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    # Our middleware writes the one line per request; uvicorn's access log would duplicate it.
    logging.getLogger("uvicorn.access").disabled = True
    # The Anthropic SDK logs request bodies (questions, dataset metadata) at DEBUG, and
    # ANTHROPIC_LOG=debug turns that on (for "anthropic" and "httpx2") when the SDK is first
    # imported: it is imported here, before the resets below, whoever imports it later.
    import anthropic  # noqa: F401  # the SDK's import-time logging setup runs now

    # HTTP clients log full URLs at INFO (Storage object keys, query strings): warnings only.
    for name in ("httpx", "httpx2", "httpcore", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    anthropic_logger = logging.getLogger("anthropic")
    anthropic_logger.setLevel(logging.WARNING)
    anthropic_logger.handlers = []
    anthropic_logger.propagate = True
    # With ANTHROPIC_LOG set, the SDK calls logging.basicConfig() on import, which adds a
    # plain stderr handler to the root logger (unscrubbed, no request id): removed here.
    # Only exact StreamHandlers on stderr go, so test-capture handlers are kept.
    for other in list(root.handlers):
        if type(other) is logging.StreamHandler and other.stream is sys.stderr:
            root.removeHandler(other)


def route_template(scope: Scope) -> str:
    """The matched route's template (path parameters as {name}), so ids never reach the logs.

    FastAPI's nested routers give the innermost route's template without the router prefix.
    Prefixes are static, so the leading request-path segments are the prefix and the
    template supplies the rest. Unmatched paths are logged as "unmatched", never echoed.
    """
    template = getattr(scope.get("route"), "path_format", None)
    if not isinstance(template, str):
        return "unmatched"
    if ":path}" in template:
        return template
    segments = str(scope.get("path", "")).split("/")
    parts = template.split("/")
    prefix = segments[: max(1, len(segments) - len(parts) + 1)]
    return "/".join(prefix + parts[1:])


class RequestContextMiddleware:
    """Assign a request id, log one line per request and contain unexpected exceptions.

    An exception that escapes the app before a response has started is logged with
    logger.exception and answered with the Appendix C internal_error shape.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = new_request_id()
        rid_token = _request_id.set(request_id)
        state = _RequestState()
        state_token = _request_state.set(state)
        started = time.perf_counter()
        status = 500
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                headers = list(message.get("headers", []))
                headers.append((REQUEST_ID_HEADER.lower().encode(), request_id.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            if response_started:
                raise
            logger.exception("unhandled error")
            await self._send_internal_error(send_wrapper)
        finally:
            self._log_request(scope, status, started, state)
            _request_state.reset(state_token)
            _request_id.reset(rid_token)

    @staticmethod
    async def _send_internal_error(send: Send) -> None:
        from app.errors import AppError, error_response  # local import: errors imports us

        response = error_response(500, "internal_error", AppError.message)
        await send(
            {
                "type": "http.response.start",
                "status": response.status_code,
                "headers": response.raw_headers,
            }
        )
        await send({"type": "http.response.body", "body": response.body})

    @staticmethod
    def _log_request(scope: Scope, status: int, started: float, state: _RequestState) -> None:
        with state.lock:
            state.written = True
            notes = dict(state.notes)
        fields: dict[str, Any] = {
            **notes,  # the line's own fields below always win (note names are checked too)
            "method": scope.get("method"),
            "route": route_template(scope),
            "status": status,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        if state.user_hash:
            fields["user"] = state.user_hash
        logger.info("request", extra={"fields": fields})
