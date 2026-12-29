"""JWKS key cache: fetch attempts are rate-limited even when the endpoint fails.

The JWKS endpoint is mocked at urllib's opener; the cache's clock is replaced by FakeClock.
"""

from __future__ import annotations

import io
import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app.auth import TokenVerifier
from app.auth import jwks as jwks_module
from app.config import JWKS_CACHE_SECONDS, JWKS_UNKNOWN_KID_COOLDOWN_SECONDS
from app.errors import ServiceUnavailableError, UnauthorizedError
from app.factory import create_app
from app.observability import current_request_id
from tests.conftest import (
    KID,
    FakeClock,
    FakeConnectionPool,
    FakeJwksEndpoint,
    TokenFactory,
    assert_error_shape,
    make_settings,
)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_outage_with_unknown_kids_makes_one_attempt_per_minute(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    jwks_endpoint.fail_with_unreachable()
    for _ in range(5):
        response = client.get("/api/me", headers=bearer(make_token(kid=uuid.uuid4().hex)))
        assert_error_shape(response, 503, "service_unavailable")
        clock.advance(5)
    assert jwks_endpoint.calls == 1

    clock.advance(40)  # 65 s after the first attempt
    client.get("/api/me", headers=bearer(make_token(kid=uuid.uuid4().hex)))
    assert jwks_endpoint.calls == 2


def test_recovers_after_outage(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    jwks_endpoint.fail_with_unreachable()
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 503
    jwks_endpoint.error = None
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 503  # cooldown
    clock.advance(61)
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    assert jwks_endpoint.calls == 2


def test_concurrent_unknown_kids_make_one_fetch(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    clock.advance(61)  # cooldown over: exactly one of the burst may refetch
    tokens = [make_token(kid=uuid.uuid4().hex) for _ in range(20)]
    start = threading.Barrier(20)

    def call(token: str) -> int:
        start.wait()
        return client.get("/api/me", headers=bearer(token)).status_code

    with ThreadPoolExecutor(max_workers=20) as pool:
        statuses = list(pool.map(call, tokens))
    assert statuses == [401] * 20
    assert jwks_endpoint.calls == 2


def test_cache_expiry_refetches_once_and_drops_removed_keys(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    clock.advance(599)
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    assert jwks_endpoint.calls == 1

    # Supabase revokes the key: after the 600 s cache lifetime it is no longer trusted.
    jwks_endpoint.jwks = {"keys": [{**jwks_endpoint.jwks["keys"][0], "kid": "rotated-key"}]}
    clock.advance(2)
    assert_error_shape(client.get("/api/me", headers=bearer(make_token())), 401, "unauthorized")
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 401
    assert jwks_endpoint.calls == 2


def test_cache_expiry_during_outage_serves_last_good_keys(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    clock.advance(601)
    jwks_endpoint.fail_with_unreachable()
    for _ in range(5):
        assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
        clock.advance(5)
    assert jwks_endpoint.calls == 2  # the refresh is still attempted at most once a minute

    # A key id the last good set does not know cannot be checked during the outage.
    response = client.get("/api/me", headers=bearer(make_token(kid="rotated-key")))
    error = assert_error_shape(response, 503, "service_unavailable")
    assert error["retry_after"] == 35  # 60 s cooldown, 25 s already passed
    assert response.headers["Retry-After"] == "35"


def test_last_good_keys_expire_after_one_hour_of_failures(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    jwks_endpoint.fail_with_unreachable()
    clock.advance(600 + 3600 - 1)
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    clock.advance(61)
    response = client.get("/api/me", headers=bearer(make_token()))
    assert_error_shape(response, 503, "service_unavailable")
    assert "Retry-After" in response.headers


def test_recovery_after_outage_replaces_last_good_keys(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    clock.advance(601)
    jwks_endpoint.fail_with_unreachable()
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200

    # The endpoint comes back with the old key revoked: stale keys are no longer used.
    jwks_endpoint.error = None
    jwks_endpoint.jwks = {"keys": [{**jwks_endpoint.jwks["keys"][0], "kid": "rotated-key"}]}
    clock.advance(61)
    assert_error_shape(client.get("/api/me", headers=bearer(make_token())), 401, "unauthorized")
    assert jwks_endpoint.calls == 3


def test_slow_refresh_does_not_block_cached_keys(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    clock.advance(61)
    jwks_endpoint.gate = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        # An unknown kid triggers a refresh that hangs on the network.
        pending = pool.submit(
            client.get, "/api/me", headers=bearer(make_token(kid=uuid.uuid4().hex))
        )
        assert jwks_endpoint.entered.wait(timeout=5)
        started = time.perf_counter()
        assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
        assert time.perf_counter() - started < 1
        jwks_endpoint.gate.set()
        assert pending.result(timeout=5).status_code == 401
    assert jwks_endpoint.calls == 2


def test_waiting_for_a_refresh_is_bounded_by_the_jwks_timeout(
    jwks_endpoint: FakeJwksEndpoint, fake_pool: FakeConnectionPool, make_token: TokenFactory
) -> None:
    client = TestClient(create_app(make_settings(jwks_timeout_s=0.3)))
    jwks_endpoint.gate = threading.Event()
    with client, ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.get, "/api/me", headers=bearer(make_token()))
        assert jwks_endpoint.entered.wait(timeout=5)
        started = time.perf_counter()
        response = client.get("/api/me", headers=bearer(make_token()))
        elapsed = time.perf_counter() - started
        # The request that started the fetch is bounded the same way (TD-017).
        assert_error_shape(first.result(timeout=5), 503, "service_unavailable")
        jwks_endpoint.gate.set()
    assert_error_shape(response, 503, "service_unavailable")
    assert 0.25 < elapsed < 2
    assert jwks_endpoint.calls == 1


def test_the_request_that_starts_a_fetch_is_bounded_and_the_late_result_is_kept(
    jwks_endpoint: FakeJwksEndpoint, fake_pool: FakeConnectionPool, make_token: TokenFactory
) -> None:
    """TD-017: urllib's timeout is per socket operation; the whole fetch is bounded here."""
    client = TestClient(create_app(make_settings(jwks_timeout_s=0.3)))
    jwks_endpoint.gate = threading.Event()  # the fetch hangs for up to 10 s
    with client:
        started = time.perf_counter()
        response = client.get("/api/me", headers=bearer(make_token()))
        elapsed = time.perf_counter() - started
        assert_error_shape(response, 503, "service_unavailable")
        assert 0.25 < elapsed < 2
        jwks_endpoint.gate.set()
        # The fetch finishes in the background and its keys are stored, so the next request
        # (well inside the 60 s cooldown) is served from the cache without a new fetch.
        deadline = time.perf_counter() + 5
        while time.perf_counter() < deadline:
            if client.get("/api/me", headers=bearer(make_token())).status_code == 200:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the late JWKS result was not stored")
    assert jwks_endpoint.calls == 1


def test_jwks_client_is_configured_with_the_total_timeout() -> None:
    settings = make_settings(jwks_timeout_s=0.7)
    jwks = TokenVerifier(settings).jwks
    assert jwks.timeout_s == settings.jwks_timeout_s  # the whole wait per request
    assert jwks.socket_timeout_s == settings.jwks_timeout_s  # each urllib socket operation


def test_every_fetch_shares_one_tls_context(
    jwks_endpoint: FakeJwksEndpoint, fake_pool: FakeConnectionPool, make_token: TokenFactory
) -> None:
    """TD-017: urllib would otherwise load the OS certificate store on every fetch."""
    for _ in range(2):
        with TestClient(create_app(make_settings())) as client:
            assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    contexts = [
        handler._context
        for handlers in jwks_endpoint.handlers
        for handler in handlers
        if isinstance(handler, urllib.request.HTTPSHandler)
    ]
    assert len(contexts) == 2
    assert contexts[0] is contexts[1]
    # Still the hardened default: certificates and host names are verified.
    assert contexts[0].verify_mode == ssl.CERT_REQUIRED
    assert contexts[0].check_hostname is True


def test_creating_the_app_builds_the_tls_context_and_fetches_reuse_it(
    jwks_endpoint: FakeJwksEndpoint,
    fake_pool: FakeConnectionPool,
    make_token: TokenFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The certificate store is loaded when the app is created, never inside a request."""
    real = ssl.create_default_context
    built: list[ssl.SSLContext] = []

    def counting(*args: object, **kwargs: object) -> ssl.SSLContext:
        context = real(*args, **kwargs)  # type: ignore[arg-type]
        built.append(context)
        return context

    monkeypatch.setattr(jwks_module.ssl, "create_default_context", counting)
    jwks_module._tls_context.cache_clear()
    try:
        app = create_app(make_settings())
        # Built at creation, before any token or fetch, and given to the JWKS client. (The
        # count is process-wide, so it is compared across the request rather than fixed at 1.)
        shared = app.state.token_verifier.jwks._client.ssl_context
        assert shared is not None and shared in built
        assert jwks_endpoint.calls == 0  # without contacting the JWKS endpoint
        built_at_creation = len(built)
        with TestClient(app) as client:
            assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
        assert jwks_endpoint.calls == 1
        assert len(built) == built_at_creation  # the request's fetch built no new context
        contexts = [
            handler._context
            for handlers in jwks_endpoint.handlers
            for handler in handlers
            if isinstance(handler, urllib.request.HTTPSHandler)
        ]
        assert contexts == [shared]
        assert shared.verify_mode == ssl.CERT_REQUIRED
        assert shared.check_hostname is True
    finally:
        jwks_module._tls_context.cache_clear()  # later tests get a context from the real call


def test_a_certificate_store_that_cannot_load_fails_app_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail closed and fast: no app, rather than one without verified TLS (security review L1)."""

    def broken(*args: object, **kwargs: object) -> ssl.SSLContext:
        raise ssl.SSLError("certificate store unavailable")

    monkeypatch.setattr(jwks_module.ssl, "create_default_context", broken)
    jwks_module._tls_context.cache_clear()
    try:
        with pytest.raises(ssl.SSLError):
            create_app(make_settings())
    finally:
        jwks_module._tls_context.cache_clear()


def test_thread_start_failure_does_not_block_later_refreshes(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Security review M1: a fetch whose thread never starts must not stay "in progress"."""
    real_start = threading.Thread.start

    def refuse(self: threading.Thread) -> None:
        if self.name == "jwks-fetch":
            raise RuntimeError("can't start new thread")
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", refuse)
    with caplog.at_level(logging.ERROR, logger="app.auth.jwks"):
        started = time.perf_counter()
        response = client.get("/api/me", headers=bearer(make_token()))
    assert_error_shape(response, 503, "service_unavailable")
    assert time.perf_counter() - started < 1  # not the 5 s JWKS timeout
    assert [r.getMessage() for r in caplog.records if r.name == "app.auth.jwks"] == [
        "JWKS fetch thread could not start"
    ]
    monkeypatch.setattr(threading.Thread, "start", real_start)
    clock.advance(61)
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    assert jwks_endpoint.calls == 1  # only the second attempt reached the endpoint


def test_many_unknown_kids_during_a_fetch_start_one_thread(
    client: TestClient, make_token: TokenFactory, jwks_endpoint: FakeJwksEndpoint
) -> None:
    jwks_endpoint.gate = threading.Event()
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = [
            pool.submit(client.get, "/api/me", headers=bearer(make_token(kid=uuid.uuid4().hex)))
            for _ in range(8)
        ]
        assert jwks_endpoint.entered.wait(timeout=5)
        fetch_threads = [t for t in threading.enumerate() if t.name == "jwks-fetch"]
        assert len(fetch_threads) == 1
        jwks_endpoint.gate.set()
        for future in pending:
            assert future.result(timeout=10).status_code in (401, 503)
    assert jwks_endpoint.calls == 1


def test_non_json_jwks_response_is_503(
    client: TestClient, make_token: TokenFactory, jwks_endpoint: FakeJwksEndpoint
) -> None:
    jwks_endpoint.raw_body = b"<html>maintenance</html>"
    response = client.get("/api/me", headers=bearer(make_token()))
    assert_error_shape(response, 503, "service_unavailable")


def test_empty_jwks_is_503(
    client: TestClient, make_token: TokenFactory, jwks_endpoint: FakeJwksEndpoint
) -> None:
    jwks_endpoint.jwks = {"keys": []}
    response = client.get("/api/me", headers=bearer(make_token()))
    assert_error_shape(response, 503, "service_unavailable")


def test_jwks_not_an_object_is_503(
    client: TestClient, make_token: TokenFactory, jwks_endpoint: FakeJwksEndpoint
) -> None:
    jwks_endpoint.raw_body = b"[1, 2, 3]"
    response = client.get("/api/me", headers=bearer(make_token()))
    assert_error_shape(response, 503, "service_unavailable")


def test_unexpected_fetch_error_leaves_no_fetch_in_progress(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    jwks_endpoint.error = RuntimeError("bug in the HTTP layer")
    seen_ids: list[str] = []

    class RequestIdAtEmit(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen_ids.append(current_request_id())

    handler = RequestIdAtEmit(level=logging.ERROR)
    logging.getLogger("app.auth.jwks").addHandler(handler)
    try:
        with caplog.at_level(logging.ERROR, logger="app.auth.jwks"):
            response = client.get("/api/me", headers=bearer(make_token()))
    finally:
        logging.getLogger("app.auth.jwks").removeHandler(handler)
    # The fetch runs in its own thread: the bug is logged there, with the request's id, and
    # the request gets a 503.
    assert_error_shape(response, 503, "service_unavailable")
    [record] = [r for r in caplog.records if r.name == "app.auth.jwks"]
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "JWKS fetch failed unexpectedly"
    assert seen_ids == [response.headers["X-Request-ID"]]
    jwks_endpoint.error = None
    clock.advance(61)
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    assert jwks_endpoint.calls == 2


def test_unknown_kid_while_refresh_fails_with_fresh_cache_is_503(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    jwks_endpoint.fail_with_unreachable()
    clock.advance(61)  # cache still fresh, cooldown over: the refresh is attempted and fails
    response = client.get("/api/me", headers=bearer(make_token(kid="rotated-key")))
    error = assert_error_shape(response, 503, "service_unavailable")
    assert error["retry_after"] == 60
    assert response.headers["Retry-After"] == "60"
    # Cached keys keep working meanwhile.
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200


def test_connection_reset_mid_body_is_treated_as_a_failed_fetch(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    jwks_endpoint.error = ConnectionResetError("reset by peer")
    assert_error_shape(
        client.get("/api/me", headers=bearer(make_token())), 503, "service_unavailable"
    )
    jwks_endpoint.error = None
    clock.advance(61)
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    clock.advance(601)
    jwks_endpoint.error = ConnectionResetError("reset by peer")
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200  # stale key


def test_key_set_without_usable_keys_keeps_the_last_good_set(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    good_key = jwks_endpoint.jwks["keys"][0]
    jwks_endpoint.jwks = {"keys": [{k: v for k, v in good_key.items() if k != "kid"}]}
    clock.advance(601)
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200  # stale key
    assert jwks_endpoint.calls == 2


def test_hanging_refresh_serves_stale_keys_after_the_jwks_timeout(
    jwks_endpoint: FakeJwksEndpoint,
    fake_pool: FakeConnectionPool,
    make_token: TokenFactory,
    clock: FakeClock,
) -> None:
    client = TestClient(create_app(make_settings(jwks_timeout_s=0.3)))
    with client, ThreadPoolExecutor(max_workers=1) as pool:
        assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
        clock.advance(601)
        jwks_endpoint.gate = threading.Event()
        first = pool.submit(client.get, "/api/me", headers=bearer(make_token()))
        assert jwks_endpoint.entered.wait(timeout=5)
        started = time.perf_counter()
        response = client.get("/api/me", headers=bearer(make_token()))
        elapsed = time.perf_counter() - started
        jwks_endpoint.gate.set()
        assert first.result(timeout=5).status_code == 200
    assert response.status_code == 200
    assert elapsed < 2


def test_waiter_is_woken_when_the_fetch_raises_unexpectedly(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
) -> None:
    jwks_endpoint.gate = threading.Event()
    jwks_endpoint.error = RuntimeError("bug in the HTTP layer")
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.get, "/api/me", headers=bearer(make_token()))
        assert jwks_endpoint.entered.wait(timeout=5)
        threading.Timer(0.1, jwks_endpoint.gate.set).start()
        started = time.perf_counter()
        response = client.get("/api/me", headers=bearer(make_token()))
        elapsed = time.perf_counter() - started
        assert_error_shape(first.result(timeout=5), 503, "service_unavailable")
    assert_error_shape(response, 503, "service_unavailable")
    assert elapsed < 2  # woken by the failed fetch, not by the 5 s JWKS timeout


def test_retry_after_is_exactly_the_cooldown_when_the_clock_has_not_moved(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    # Windows' monotonic clock often does not advance within one request. At this value
    # (a + 60) - a is a hair above 60 in floating point, which used to round up to 61.
    clock.now = 254.83787681536361
    jwks_endpoint.fail_with_unreachable()
    response = client.get("/api/me", headers=bearer(make_token()))
    error = assert_error_shape(response, 503, "service_unavailable")
    assert error["retry_after"] == 60
    assert response.headers["Retry-After"] == "60"


# ----- TD-036 (security review step 7.4, B-L6): a hung fetch is abandoned after the cooldown -----


class ScriptedJwksEndpoint:
    """Each fetch takes the next step: hold until its gate opens, then answer its key set (or
    fail). The opener is urllib's, as FakeJwksEndpoint replaces it."""

    def __init__(self, steps: list[tuple[threading.Event | None, dict[str, Any] | None]]) -> None:
        self.steps = steps
        self.calls = 0
        self.entered = [threading.Event() for _ in steps]

    def build_opener(self, *handlers: Any) -> ScriptedJwksEndpoint:
        return self

    def open(self, request: Any, timeout: float) -> io.BytesIO:
        index = self.calls
        self.calls += 1
        gate, key_set = self.steps[index]
        self.entered[index].set()
        if gate is not None:
            gate.wait(timeout=10)
        if key_set is None:
            raise urllib.error.URLError("connection refused")
        return io.BytesIO(json.dumps(key_set).encode("utf-8"))


def other_key_set(jwks: dict[str, Any]) -> dict[str, Any]:
    key = ec.generate_private_key(ec.SECP256R1())
    public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    public.update({"kid": "other-key", "alg": "ES256", "use": "sig"})
    return {"keys": [public]}


def join_fetch_threads() -> None:
    for thread in threading.enumerate():
        if thread.name == "jwks-fetch":
            thread.join(timeout=5)


def scripted(
    monkeypatch: pytest.MonkeyPatch, steps: list[tuple[threading.Event | None, Any]]
) -> tuple[ScriptedJwksEndpoint, jwks_module.JwksKeyCache]:
    endpoint = ScriptedJwksEndpoint(steps)
    monkeypatch.setattr(jwt.jwks_client.urllib.request, "build_opener", endpoint.build_opener)
    cache = jwks_module.JwksKeyCache("https://test-project.supabase.co/jwks", 0.2)
    return endpoint, cache


@pytest.mark.parametrize("late", ["other keys", "failure"])
def test_an_abandoned_fetch_that_finishes_late_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, jwks: dict[str, Any], clock: FakeClock, late: str
) -> None:
    hung = threading.Event()
    late_set = other_key_set(jwks) if late == "other keys" else None
    endpoint, cache = scripted(monkeypatch, [(hung, late_set), (None, jwks), (None, jwks)])
    try:
        with pytest.raises(ServiceUnavailableError):
            cache.get_key(KID)  # the first fetch hangs past the JWKS timeout
        clock.advance(JWKS_UNKNOWN_KID_COOLDOWN_SECONDS)
        # Past the cooldown: the hung fetch is abandoned and a new one serves the key.
        assert cache.get_key(KID).key_id == KID
        assert endpoint.calls == 2
        clock.advance(30)  # still inside the cooldown of the second fetch
        hung.set()
        join_fetch_threads()
    finally:
        hung.set()
    # Keys and failed flag unchanged: the key is served, and an unknown kid is 401 (keys fresh,
    # fetching works), with no new fetch inside the cooldown.
    assert cache.get_key(KID).key_id == KID
    with pytest.raises(UnauthorizedError):
        cache.get_key("other-key")
    assert endpoint.calls == 2
    # Fetch time unchanged: the keys expire JWKS_CACHE_SECONDS after the second fetch, not
    # after the late one (30 s later), so this request fetches again.
    clock.advance(JWKS_CACHE_SECONDS - 30)
    assert cache.get_key(KID).key_id == KID
    assert endpoint.calls == 3


def test_at_most_two_abandoned_fetches_then_no_new_fetch(
    monkeypatch: pytest.MonkeyPatch, jwks: dict[str, Any], clock: FakeClock
) -> None:
    gates = [threading.Event() for _ in range(3)]
    endpoint, cache = scripted(monkeypatch, [(gate, jwks) for gate in gates])
    try:
        for _ in range(3):
            with pytest.raises(ServiceUnavailableError):
                cache.get_key(KID)
            clock.advance(JWKS_UNKNOWN_KID_COOLDOWN_SECONDS)
        # Two fetches abandoned, the third hung: no fourth fetch, answered at once as failing.
        started = time.perf_counter()
        with pytest.raises(ServiceUnavailableError):
            cache.get_key(KID)
        assert time.perf_counter() - started < 0.15
        assert endpoint.calls == 3
    finally:
        for gate in gates:
            gate.set()
        join_fetch_threads()
    # The current (third) fetch's late result is kept, as before TD-036.
    assert cache.get_key(KID).key_id == KID
    assert endpoint.calls == 3


def test_a_waiter_on_an_abandoned_fetch_gets_503_never_401(
    monkeypatch: pytest.MonkeyPatch, jwks: dict[str, Any], clock: FakeClock
) -> None:
    """Review of the step 7.4 fixes, L2: an abandoned fetch counts as failing for its waiters,
    so a valid token with a newly rotated kid is never told to sign in again."""
    hung = threading.Event()
    endpoint = ScriptedJwksEndpoint([(None, jwks), (hung, None), (None, jwks)])
    monkeypatch.setattr(jwt.jwks_client.urllib.request, "build_opener", endpoint.build_opener)
    cache = jwks_module.JwksKeyCache("https://test-project.supabase.co/jwks", 1.0)
    try:
        assert cache.get_key(KID).key_id == KID  # keys fresh
        clock.advance(JWKS_UNKNOWN_KID_COOLDOWN_SECONDS)
        with pytest.raises(ServiceUnavailableError):
            cache.get_key("rotated")  # the second fetch hangs
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiter = pool.submit(cache.get_key, "rotated")  # waits on the hung fetch
            time.sleep(0.2)
            clock.advance(JWKS_UNKNOWN_KID_COOLDOWN_SECONDS)
            with pytest.raises(UnauthorizedError):
                cache.get_key("rotated")  # abandons it; a new fetch works: unknown kid
            with pytest.raises(ServiceUnavailableError):
                waiter.result(timeout=5)
        assert endpoint.calls == 3
    finally:
        hung.set()
        join_fetch_threads()
