"""Host limits in Settings (TD-032, TD-069): defaults, bounds, the shutdown budget, and that
each setting is the one the app uses."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.ai.context as context
import app.questions.store as store
from app.config import Settings
from app.factory import create_app
from app.schemas.conversations import QUESTION_CHARS
from tests.conftest import FakeConnectionPool, make_settings
from tests.questions.test_store import make_world

# The values these limits had as constants before TD-032/TD-069: the defaults must not move.
DEFAULTS: dict[str, float] = {
    "frame_cache_entries": 3,
    "parse_wait_s": 10.0,
    "parse_retry_after_s": 10,
    "preview_rows": 50,
    "rerun_slots": 2,
    "shutdown_wait_s": 2.0,
    "shutdown_db_wait_s": 1.0,
    "shutdown_statement_s": 1.0,
    "pool_close_s": 1.0,
}

# (setting, lowest allowed, highest allowed, just below, just above)
BOUNDS: list[tuple[str, float, float, float, float]] = [
    ("frame_cache_entries", 1, 5, 0, 6),
    ("parse_wait_s", 0.01, 30, 0, 30.01),
    ("parse_retry_after_s", 1, 60, 0, 61),
    ("preview_rows", 1, 50, 0, 51),
    ("rerun_slots", 1, 8, 0, 9),
    # Its field limit is 5, but the budget is stricter: 4 + 4.97 + 3 x 0.01 = 9.
    ("shutdown_wait_s", 0, 4.97, -0.01, 5.01),
    ("shutdown_db_wait_s", 0.01, 3, 0.009, 3.01),
    ("shutdown_statement_s", 0.01, 3, 0.009, 3.01),
    ("pool_close_s", 0.01, 3, 0.009, 3.01),
]

# The shutdown values other than the one under test, lowered so the budget does not decide a
# bounds test.
LOW_SHUTDOWN = {
    "shutdown_wait_s": 0.01,
    "shutdown_db_wait_s": 0.01,
    "shutdown_statement_s": 0.01,
    "pool_close_s": 0.01,
}
SHUTDOWN_NAMES = tuple(LOW_SHUTDOWN)


def _with(name: str, value: Any) -> Settings:
    extra = {k: v for k, v in LOW_SHUTDOWN.items() if k != name} if name in LOW_SHUTDOWN else {}
    return make_settings(**extra, **{name: value})


def test_defaults_are_the_former_constants() -> None:
    s = make_settings()
    assert {name: getattr(s, name) for name in DEFAULTS} == DEFAULTS


@pytest.mark.parametrize(("name", "low", "high", "below", "above"), BOUNDS)
def test_bounds(name: str, low: float, high: float, below: float, above: float) -> None:
    assert getattr(_with(name, low), name) == low
    assert getattr(_with(name, high), name) == high
    for bad in (below, above, -1):
        with pytest.raises(ValidationError, match=name):
            _with(name, bad)


@pytest.mark.parametrize("name", [b[0] for b in BOUNDS])
@pytest.mark.parametrize("text", ["nan", "NaN", "inf", "-inf", "Infinity", "ten", "", "1e999"])
def test_not_a_finite_number_is_refused(name: str, text: str) -> None:
    if text == "":  # an empty environment variable means unset (env_ignore_empty)
        with pytest.raises(ValidationError):
            _with(name, text)  # passed directly, it is not a number
        return
    with pytest.raises(ValidationError, match=name):
        _with(name, text)


def test_shutdown_wait_s_has_its_own_upper_limit_of_5() -> None:
    """Refused by the field limit itself, before the budget is checked."""
    with pytest.raises(ValidationError, match="less than or equal to 5") as raised:
        _with("shutdown_wait_s", 5.01)
    assert "shutdown times" not in str(raised.value)


@pytest.mark.parametrize("name", ["shutdown_db_wait_s", "shutdown_statement_s", "pool_close_s"])
@pytest.mark.parametrize("value", [0, 0.0005, 1e-4])
def test_a_shutdown_limit_cannot_round_to_no_limit(name: str, value: float) -> None:
    """Under 1 ms the statement limit would become statement_timeout '0' (no limit), and 0
    falls back to the 5 s or 15 s settings (security review, low)."""
    with pytest.raises(ValidationError, match=name):
        _with(name, value)


def test_a_wrong_environment_value_stops_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FRAME_CACHE_ENTRIES", "0")
    with pytest.raises(ValidationError, match="frame_cache_entries"):
        make_settings()
    monkeypatch.setenv("FRAME_CACHE_ENTRIES", "4")
    monkeypatch.setenv("PARSE_WAIT_S", "nan")
    with pytest.raises(ValidationError, match="parse_wait_s"):
        make_settings()


# ----- the shutdown budget -----


def test_the_default_shutdown_times_fill_the_budget_exactly() -> None:
    s = make_settings()
    planned = 4 + s.shutdown_wait_s + s.shutdown_db_wait_s + s.shutdown_statement_s
    assert planned + s.pool_close_s == 9


@pytest.mark.parametrize("name", SHUTDOWN_NAMES)
def test_any_longer_shutdown_time_is_refused(name: str) -> None:
    with pytest.raises(ValidationError, match="shutdown times add up to 9.1 s") as raised:
        make_settings(**{name: DEFAULTS[name] + 0.1})
    message = str(raised.value)
    for env in ("SHUTDOWN_WAIT_S", "SHUTDOWN_DB_WAIT_S", "SHUTDOWN_STATEMENT_S", "POOL_CLOSE_S"):
        assert env in message
    assert "Cloud Run's 10 s" in message


def test_one_time_can_grow_when_another_shrinks() -> None:
    s = make_settings(shutdown_wait_s=1.5, shutdown_db_wait_s=1.5)
    assert (s.shutdown_wait_s, s.shutdown_db_wait_s) == (1.5, 1.5)


def test_a_total_of_exactly_nine_is_not_refused_by_float_rounding() -> None:
    s = make_settings(shutdown_wait_s=1.9, shutdown_db_wait_s=1.1)
    assert (s.shutdown_wait_s, s.shutdown_db_wait_s) == (1.9, 1.1)
    # Totals of exactly 9 whose plain float sum is 9.000000000000002.
    for wait, db_wait, statement, close in [
        (4.37, 0.03, 0.3, 0.3),
        (4.69, 0.01, 0.1, 0.2),
        (4.53, 0.07, 0.1, 0.3),
    ]:
        assert sum((4, wait, db_wait, statement, close)) > 9
        s = make_settings(
            shutdown_wait_s=wait,
            shutdown_db_wait_s=db_wait,
            shutdown_statement_s=statement,
            pool_close_s=close,
        )
        assert s.shutdown_wait_s == wait
    with pytest.raises(ValidationError, match="9.01 s"):
        make_settings(shutdown_wait_s=1.91, shutdown_db_wait_s=1.1)


# ----- each setting is the one the app uses -----


def _frame() -> pd.DataFrame:
    return pd.DataFrame({"a": [1]})


def test_the_app_uses_frame_cache_entries_and_rerun_slots(fake_pool: FakeConnectionPool) -> None:
    import uuid

    application = create_app(make_settings(frame_cache_entries=1, rerun_slots=1))
    cache = application.state.frame_cache
    first, second = uuid.uuid4(), uuid.uuid4()
    cache.put(first, _frame())
    cache.put(second, _frame())
    assert len(cache) == 1 and cache.get(first) is None and cache.get(second) is not None
    slots = application.state.export_slots
    assert slots.try_acquire() and not slots.try_acquire()

    defaults = create_app(make_settings())
    for i in range(4):
        defaults.state.frame_cache.put(uuid.uuid4(), _frame())
        assert len(defaults.state.frame_cache) == min(i + 1, 3)
    assert [defaults.state.export_slots.try_acquire() for _ in range(3)] == [True, True, False]


def test_shutdown_closes_the_pool_with_pool_close_s(
    fake_pool: FakeConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[float] = []
    monkeypatch.setattr(fake_pool, "close", lambda timeout=0: closed.append(timeout))
    application = create_app(make_settings(pool_close_s=0.5, shutdown_wait_s=0))
    with TestClient(application), application.state.database.connection():  # opens the pool
        pass
    assert closed == [0.5]


@pytest.mark.parametrize(("wait_s", "statement_s"), [(None, None), (0.5, 0.7)])
def test_fail_claims_uses_the_shutdown_settings(
    monkeypatch: pytest.MonkeyPatch, wait_s: float | None, statement_s: float | None
) -> None:
    overrides = {} if wait_s is None else {"shutdown_db_wait_s": wait_s}
    if statement_s is not None:
        overrides["shutdown_statement_s"] = statement_s
    world = make_world(monkeypatch, **overrides)
    try:
        req = world.request("a?")
        claim = world.store.claim(req, world.slots).claim
        assert claim is not None
        waits: list[float | None] = []
        statement_ms: list[str] = []
        inner = world.db.connection

        def connection(timeout: float | None = None) -> Any:
            waits.append(timeout)
            return inner(timeout)

        monkeypatch.setattr(world.db, "connection", connection)
        query = "select set_config('statement_timeout', %s, true)"
        world.db.handlers[query] = lambda conn, ms: statement_ms.append(ms) or _one_row()
        assert world.store.fail_claims([(req, claim)]) == 1
        assert waits == [wait_s or 1.0]
        assert statement_ms == [str(int((statement_s or 1.0) * 1000))]
    finally:
        world.database.close()


def _one_row() -> Any:
    from tests.fakes import _Result

    return _Result([("",)])


# ----- one constant for each formerly duplicated pair -----


def test_duplicated_limits_are_one_constant() -> None:
    assert store.TURNS is context.TURNS
    assert store.TURNS == 6
    assert context.QUESTION is QUESTION_CHARS
    assert QUESTION_CHARS == 1000
