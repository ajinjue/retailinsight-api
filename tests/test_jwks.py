"""JWKS key cache: fetch attempts are rate-limited even when the endpoint fails.

The JWKS endpoint is mocked at urllib's opener; the cache's clock is replaced by FakeClock.
"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from tests.conftest import FakeClock, FakeJwksEndpoint, TokenFactory, assert_error_shape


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


def test_cache_expiry_during_outage_fails_fast(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    clock.advance(601)
    jwks_endpoint.fail_with_unreachable()
    for _ in range(5):
        response = client.get("/api/me", headers=bearer(make_token()))
        assert_error_shape(response, 503, "service_unavailable")
    assert jwks_endpoint.calls == 2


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
