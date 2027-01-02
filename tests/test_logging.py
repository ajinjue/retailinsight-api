"""JSON log lines never carry exception messages, which can quote data values (TD-014)."""

from __future__ import annotations

import json
import logging
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import errors as pg_errors

from app.observability import JsonFormatter

# What PostgreSQL sends for a unique violation: the DETAIL line quotes the key's values.
PSYCOPG_MESSAGE = (
    'duplicate key value violates unique constraint "usage_counters_pkey"\n'
    "DETAIL:  Key (user_id, usage_date)=(alice@example.com, 1999-07-14) already exists."
)
# Kept out of the raise lines: tracebacks show source lines, which are code, not data.
CELL_MESSAGE = "could not convert string to float: '$1,234.50'"
KEY_MESSAGE = "Customer: Jane Doe"
NOTE = "row 17: 'secret note value'"
DATA_VALUES = ("alice@example.com", "1999-07-14", "Key (user_id", "already exists")


def formatted_errors(caplog: pytest.LogCaptureFixture) -> list[dict[str, str]]:
    formatter = JsonFormatter()
    return [
        json.loads(formatter.format(r))
        for r in caplog.records
        if r.levelno == logging.ERROR and r.exc_info
    ]


def test_psycopg_detail_never_reaches_the_log(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    @app.get("/duplicate")
    def duplicate() -> None:
        try:
            raise pg_errors.UniqueViolation(PSYCOPG_MESSAGE)
        except pg_errors.UniqueViolation as exc:
            raise RuntimeError(f"could not save the row: {exc}") from exc

    caplog.set_level(logging.ERROR)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/duplicate").status_code == 500
    [entry] = formatted_errors(caplog)
    line = json.dumps(entry)
    for value in DATA_VALUES:
        assert value not in line
    trace = entry["exc_info"]
    # Still useful: both exception types, the SQLSTATE, the chain and the frames.
    assert "psycopg.errors.UniqueViolation: [message removed] sqlstate=23505" in trace
    assert "builtins.RuntimeError: [message removed]" in trace
    assert "direct cause of the following exception" in trace
    assert trace.index("UniqueViolation") < trace.index("RuntimeError")
    assert "in duplicate" in trace


def test_implicit_chain_and_cell_values_are_scrubbed() -> None:
    try:
        try:
            raise ValueError(CELL_MESSAGE)
        except ValueError:
            raise KeyError(KEY_MESSAGE) from None
    except KeyError:
        suppressed = sys.exc_info()
    try:
        try:
            raise ValueError(CELL_MESSAGE)
        except ValueError:
            raise KeyError(KEY_MESSAGE)  # noqa: B904 - implicit chaining on purpose
    except KeyError:
        implicit = sys.exc_info()

    formatter = JsonFormatter()
    record = logging.LogRecord("app", logging.ERROR, __file__, 1, "failed", None, implicit)
    trace = json.loads(formatter.format(record))["exc_info"]
    assert "$1,234.50" not in trace
    assert "Jane Doe" not in trace
    assert "builtins.ValueError: [message removed]" in trace
    assert "During handling of the above exception" in trace

    record = logging.LogRecord("app", logging.ERROR, __file__, 1, "failed", None, suppressed)
    trace = json.loads(formatter.format(record))["exc_info"]
    assert "ValueError" not in trace  # "from None" hides the context, as in the standard format
    assert "builtins.KeyError: [message removed]" in trace


def test_exception_notes_are_left_out() -> None:
    try:
        error = ValueError("bad row")
        error.add_note(NOTE)
        raise error
    except ValueError:
        info = sys.exc_info()
    record = logging.LogRecord("app", logging.ERROR, __file__, 1, "failed", None, info)
    line = JsonFormatter().format(record)
    assert "secret note value" not in line
    assert "bad row" not in line


def test_exception_group_members_are_shown_without_messages() -> None:
    try:
        raise ExceptionGroup(
            "tasks failed", [pg_errors.UniqueViolation(PSYCOPG_MESSAGE), ValueError(CELL_MESSAGE)]
        )
    except ExceptionGroup:
        info = sys.exc_info()
    record = logging.LogRecord("app", logging.ERROR, __file__, 1, "failed", None, info)
    trace = json.loads(JsonFormatter().format(record))["exc_info"]
    assert "builtins.ExceptionGroup: [message removed]" in trace
    assert "member 1:" in trace
    assert "psycopg.errors.UniqueViolation: [message removed] sqlstate=23505" in trace
    assert "builtins.ValueError: [message removed]" in trace
    for value in (*DATA_VALUES, "$1,234.50", "tasks failed"):
        assert value not in trace


def test_exception_passed_as_log_argument_is_reduced_to_its_type() -> None:
    error = pg_errors.UniqueViolation(PSYCOPG_MESSAGE)
    formatter = JsonFormatter()
    record = logging.LogRecord(
        "psycopg.pool", logging.WARNING, __file__, 1, "error in %r: %s", ("pool", error), None
    )
    message = json.loads(formatter.format(record))["message"]
    assert (
        message
        == "error in 'pool': psycopg.errors.UniqueViolation: [message removed] sqlstate=23505"
    )
    record = logging.LogRecord(
        "app", logging.WARNING, __file__, 1, "failed: %(err)s", ({"err": error},), None
    )
    assert "alice@example.com" not in formatter.format(record)
    plain = logging.LogRecord("app", logging.INFO, __file__, 1, "n=%d", (3,), None)
    assert json.loads(formatter.format(plain))["message"] == "n=3"


def test_anthropic_sdk_debug_logs_stay_off() -> None:
    """The SDK logs request bodies (questions) at DEBUG; ANTHROPIC_LOG must not enable it."""
    from app.observability import configure_logging

    sdk = logging.getLogger("anthropic")
    sdk.setLevel(logging.DEBUG)  # what ANTHROPIC_LOG=debug does at import
    configure_logging("DEBUG")
    assert not sdk.isEnabledFor(logging.INFO)
    assert not logging.getLogger("anthropic._base_client").isEnabledFor(logging.DEBUG)
    assert sdk.isEnabledFor(logging.WARNING)


def test_the_sdks_basic_config_handler_is_removed() -> None:
    """ANTHROPIC_LOG makes the SDK add a plain stderr handler to the root logger."""
    from app.observability import configure_logging

    root = logging.getLogger()
    stray = logging.StreamHandler(sys.stderr)
    root.addHandler(stray)
    try:
        configure_logging("INFO")
        assert stray not in root.handlers
    finally:
        root.removeHandler(stray)


def test_anthropic_log_debug_cannot_turn_sdk_logging_on() -> None:
    """With ANTHROPIC_LOG=debug set before the SDK is first imported (in a fresh process),
    configure_logging still leaves the SDK at WARNING and only the JSON handler on root."""
    import os
    import subprocess
    from pathlib import Path

    probe = "\n".join(
        [
            "import logging",
            "from app.observability import configure_logging",
            "configure_logging('DEBUG')",
            "import anthropic",
            "root = logging.getLogger()",
            "print(logging.getLogger('anthropic').isEnabledFor(logging.INFO),"
            " logging.getLogger('httpx2').isEnabledFor(logging.INFO), len(root.handlers))",
        ]
    )
    done = subprocess.run(  # noqa: S603 - a fixed interpreter and probe
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "ANTHROPIC_LOG": "debug"},
        timeout=60,
        check=False,
    )
    assert done.stdout.strip() == "False False 1", done.stderr


# TD-099: a log call's fields never replace the line's own keys, and nothing is lost.
FAKE_FIELDS = {
    "ts": "1999-01-01T00:00:00",
    "level": "DEBUG",
    "severity": "DEBUG",
    "logger": "fake.logger",
    "message": "fake message",
    "request_id": "req_fake",
    "exc_info": "fake trace",
    "field_level": "an existing field",
    "rows": 3,
}


def _record_with_fake_fields() -> logging.LogRecord:
    try:
        raise ValueError("bad row")
    except ValueError:
        info = sys.exc_info()
    record = logging.LogRecord("app.test", logging.WARNING, __file__, 1, "real", None, info)
    record.fields = dict(FAKE_FIELDS)
    return record


def test_log_fields_never_replace_the_line_keys_inside_a_request(app: FastAPI) -> None:
    @app.get("/log-line")
    def log_line() -> dict[str, str]:
        return {"line": JsonFormatter().format(_record_with_fake_fields())}

    with TestClient(app) as client:
        response = client.get("/log-line")
    entry = json.loads(response.json()["line"])
    assert entry["request_id"] == response.headers["X-Request-ID"]
    assert entry["level"] == "WARNING"
    assert entry["severity"] == "WARNING"
    assert entry["logger"] == "app.test"
    assert entry["message"] == "real"
    assert entry["ts"] != FAKE_FIELDS["ts"]
    assert "builtins.ValueError: [message removed]" in entry["exc_info"]
    # Every clashing value is kept under its own name; an existing name is never overwritten.
    assert entry["field_ts"] == FAKE_FIELDS["ts"]
    assert entry["field_field_level"] == "DEBUG"
    assert entry["field_level"] == "an existing field"
    assert entry["field_severity"] == "DEBUG"
    assert entry["field_logger"] == "fake.logger"
    assert entry["field_message"] == "fake message"
    assert entry["field_request_id"] == "req_fake"
    assert entry["field_exc_info"] == "fake trace"
    assert entry["rows"] == 3
    assert len(entry) == len(FAKE_FIELDS) + 7  # the line's seven keys plus every field


def test_a_request_id_field_never_passes_for_the_request_id_outside_a_request() -> None:
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, "real", None, None)
    record.fields = {"request_id": "req_fake", "rows": 3}
    entry = json.loads(JsonFormatter().format(record))
    assert "request_id" not in entry
    assert entry["field_request_id"] == "req_fake"
    assert entry["rows"] == 3


class _Named:
    """A non-text key whose text is one of the line's own keys."""

    def __str__(self) -> str:
        return "level"


def test_keys_that_read_the_same_are_all_kept() -> None:
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, "real", None, None)
    record.fields = {1: "number", "1": "text", _Named(): "object"}
    entry = json.loads(JsonFormatter().format(record))
    assert entry["level"] == "INFO"
    assert entry["field_level"] == "object"
    assert {entry["1"], entry["field_1"]} == {"number", "text"}


# Google Cloud Logging reads "severity", not "level": every line carries both.
@pytest.mark.parametrize(
    ("levelno", "name"),
    [
        (logging.DEBUG, "DEBUG"),
        (logging.INFO, "INFO"),
        (logging.WARNING, "WARNING"),
        (logging.ERROR, "ERROR"),
        (logging.CRITICAL, "CRITICAL"),
    ],
)
def test_each_standard_level_has_the_severity_google_reads(levelno: int, name: str) -> None:
    record = logging.LogRecord("app.test", levelno, __file__, 1, "real", None, None)
    entry = json.loads(JsonFormatter().format(record))
    assert entry["severity"] == name
    assert entry["level"] == name


@pytest.mark.parametrize(("levelno", "name"), [(25, "INFO"), (45, "ERROR"), (5, "DEFAULT")])
def test_a_custom_level_maps_down_to_a_severity_google_accepts(levelno: int, name: str) -> None:
    record = logging.LogRecord("app.test", levelno, __file__, 1, "real", None, None)
    entry = json.loads(JsonFormatter().format(record))
    assert entry["severity"] == name


def test_a_logged_exception_is_an_error_and_stays_scrubbed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR, logger="app.test"):
        try:
            raise ValueError(CELL_MESSAGE)
        except ValueError:
            logging.getLogger("app.test").exception("failed")
    [entry] = formatted_errors(caplog)
    assert entry["severity"] == "ERROR"
    assert entry["level"] == "ERROR"
    assert "builtins.ValueError: [message removed]" in entry["exc_info"]
    assert CELL_MESSAGE not in json.dumps(entry)


def test_a_uvicorn_warning_reaches_stdout_with_its_severity(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from app.observability import configure_logging

    configure_logging("INFO")
    root = logging.getLogger()
    try:
        capsys.readouterr()
        logging.getLogger("uvicorn.error").warning("Invalid HTTP request received.")
        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    finally:
        for handler in [h for h in root.handlers if type(h).__name__ == "_JsonStdoutHandler"]:
            root.removeHandler(handler)
    [entry] = [line for line in lines if line["logger"] == "uvicorn.error"]
    assert entry["severity"] == "WARNING"
    assert entry["level"] == "WARNING"
    assert entry["message"] == "Invalid HTTP request received."
