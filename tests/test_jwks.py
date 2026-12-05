"""JWKS key cache: fetch attempts are rate-limited even when the endpoint fails.

The JWKS endpoint is mocked at urllib's opener; the cache's clock is replaced by FakeClock.
"""

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from app.factory import create_app
from tests.conftest import (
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
        jwks_endpoint.gate.set()
        assert first.result(timeout=5).status_code == 200
    assert_error_shape(response, 503, "service_unavailable")
    assert 0.25 < elapsed < 2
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
) -> None:
    jwks_endpoint.error = RuntimeError("bug in the HTTP layer")
    assert_error_shape(client.get("/api/me", headers=bearer(make_token())), 500, "internal_error")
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
        assert first.result(timeout=5).status_code == 500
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
