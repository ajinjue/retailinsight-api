"""JWT verification through the public API (GET /api/me)."""

from __future__ import annotations

import time
import uuid
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app.factory import create_app
from tests.conftest import (
    FakeClock,
    FakeConnectionPool,
    FakeJwksEndpoint,
    SilentServer,
    TokenFactory,
    assert_error_shape,
    make_settings,
)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_valid_token_returns_identity_and_limits(
    client: TestClient, make_token: TokenFactory
) -> None:
    user_id = str(uuid.uuid4())
    response = client.get("/api/me", headers=bearer(make_token(sub=user_id, email="a@b.test")))
    assert response.status_code == 200, response.text
    assert response.json() == {
        "user_id": user_id,
        "is_anonymous": False,
        "usage": {
            "questions_used": 0,
            "questions_limit": 30,
            "uploads_used": 0,
            "uploads_limit": 10,
        },
    }
    assert response.headers["X-Request-ID"].startswith("req_")


def test_guest_token_gets_guest_limits(client: TestClient, make_token: TokenFactory) -> None:
    response = client.get("/api/me", headers=bearer(make_token(is_anonymous=True, email="")))
    assert response.status_code == 200
    body = response.json()
    assert body["is_anonymous"] is True
    assert body["usage"]["questions_limit"] == 15
    assert body["usage"]["uploads_limit"] == 0


def test_missing_token(client: TestClient) -> None:
    response = client.get("/api/me")
    assert_error_shape(response, 401, "unauthorized")
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("header", ["Basic abc", "Bearer", "Bearer not-a-jwt", "token"])
def test_malformed_authorization_header(client: TestClient, header: str) -> None:
    assert_error_shape(
        client.get("/api/me", headers={"Authorization": header}), 401, "unauthorized"
    )


def test_expired_token(client: TestClient, make_token: TokenFactory) -> None:
    token = make_token(expires_in=-60)
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_wrong_audience(client: TestClient, make_token: TokenFactory) -> None:
    token = make_token(aud="anon")
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_wrong_issuer(client: TestClient, make_token: TokenFactory) -> None:
    token = make_token(iss="https://other-project.supabase.co/auth/v1")
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_signature_from_another_key(client: TestClient, make_token: TokenFactory) -> None:
    other_key = ec.generate_private_key(ec.SECP256R1())
    token = make_token(key=other_key)
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_token_without_kid(client: TestClient, make_token: TokenFactory) -> None:
    assert_error_shape(
        client.get("/api/me", headers=bearer(make_token(kid=None))), 401, "unauthorized"
    )


def test_non_uuid_subject(client: TestClient, make_token: TokenFactory) -> None:
    token = make_token(sub="not-a-uuid")
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_missing_exp_claim(client: TestClient, private_key: ec.EllipticCurvePrivateKey) -> None:
    payload = {"sub": str(uuid.uuid4()), "aud": "authenticated", "iss": make_settings().jwt_issuer}
    token = jwt.encode(payload, private_key, algorithm="ES256", headers={"kid": "test-key-1"})
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_alg_none_rejected(client: TestClient) -> None:
    payload = {"sub": str(uuid.uuid4()), "aud": "authenticated", "exp": int(time.time()) + 60}
    token = jwt.encode(payload, None, algorithm="none")
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_hs256_rejected_without_secret(client: TestClient, make_token: TokenFactory) -> None:
    token = make_token(key="x" * 32, algorithm="HS256")
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_hs256_accepted_with_secret(
    jwks_endpoint: FakeJwksEndpoint, fake_pool: FakeConnectionPool, make_token: TokenFactory
) -> None:
    secret = "legacy-test-secret-at-least-32-bytes!"
    app = create_app(make_settings(supabase_jwt_secret=secret))
    with TestClient(app) as client:
        good = client.get("/api/me", headers=bearer(make_token(key=secret, algorithm="HS256")))
        bad = client.get("/api/me", headers=bearer(make_token(key="y" * 40, algorithm="HS256")))
    assert good.status_code == 200
    assert_error_shape(bad, 401, "unauthorized")
    assert jwks_endpoint.calls == 0


def test_jwks_fetched_once_and_cached(
    client: TestClient, make_token: TokenFactory, jwks_endpoint: FakeJwksEndpoint
) -> None:
    for _ in range(3):
        assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    assert jwks_endpoint.calls == 1


def test_unknown_kid_refetches_at_most_once_per_minute(
    client: TestClient,
    make_token: TokenFactory,
    jwks_endpoint: FakeJwksEndpoint,
    clock: FakeClock,
) -> None:

    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    assert jwks_endpoint.calls == 1  # initial fetch

    # A burst of tokens with random key ids inside the cooldown: no further fetches.
    clock.advance(10)
    for _ in range(5):
        response = client.get("/api/me", headers=bearer(make_token(kid=uuid.uuid4().hex)))
        assert_error_shape(response, 401, "unauthorized")
    assert jwks_endpoint.calls == 1

    # After 60 seconds one unknown kid may refetch (a rotated key), then the cooldown restarts.
    clock.advance(51)
    for _ in range(5):
        response = client.get("/api/me", headers=bearer(make_token(kid=uuid.uuid4().hex)))
        assert_error_shape(response, 401, "unauthorized")
    assert jwks_endpoint.calls == 2

    # Known keys keep working from the cache throughout.
    assert client.get("/api/me", headers=bearer(make_token())).status_code == 200
    assert jwks_endpoint.calls == 2


def test_jwks_unreachable_returns_503(
    client: TestClient, make_token: TokenFactory, jwks_endpoint: FakeJwksEndpoint
) -> None:
    jwks_endpoint.fail_with_unreachable()
    response = client.get("/api/me", headers=bearer(make_token()))
    error = assert_error_shape(response, 503, "service_unavailable")
    # The next attempt is allowed after the 60 s cooldown, so clients are told when to retry.
    assert error["retry_after"] == 60
    assert response.headers["Retry-After"] == "60"


def _td017_timed(monkeypatch: pytest.MonkeyPatch, log: list[str], owner: Any, name: str) -> None:
    """TEMPORARY (TD-017 diagnosis): record how long each call of owner.name takes."""
    import functools

    original = getattr(owner, name)

    @functools.wraps(original)
    def timed(*args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        try:
            return original(*args, **kwargs)
        except BaseException as exc:
            log.append(f"{name} raised {type(exc).__name__}")
            raise
        finally:
            log.append(f"{name}={time.perf_counter() - started:.3f}s")

    monkeypatch.setattr(owner, name, timed)


def test_jwks_slow_times_out_with_503(
    silent_server: SilentServer, make_token: TokenFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Real network call to a local server that never answers: the JWKS timeout must fire.
    import http.client
    import socket
    import urllib.request
    import warnings

    import jwt

    from app.auth.jwks import JwksKeyCache

    log: list[str] = []
    for owner, name in (
        (urllib.request, "getproxies"),
        (urllib.request, "proxy_bypass"),
        (urllib.request, "build_opener"),
        (urllib.request.OpenerDirector, "open"),
        (urllib.request.ProxyHandler, "__init__"),
        (urllib.request.HTTPSHandler, "__init__"),
        (__import__("ssl"), "create_default_context"),
        (__import__("ssl").SSLContext, "load_default_certs"),
        (socket, "getfqdn"),
        (socket, "gethostbyname"),
        (socket, "getaddrinfo"),
        (socket, "create_connection"),
        (http.client.HTTPConnection, "request"),
        (http.client.HTTPConnection, "getresponse"),
        (jwt.PyJWKClient, "fetch_data"),
        (JwksKeyCache, "_fetch"),
        (JwksKeyCache, "get_key"),
    ):
        _td017_timed(monkeypatch, log, owner, name)
    local_url = f"http://127.0.0.1:{silent_server.port}"
    settings = make_settings(supabase_url=local_url, jwks_timeout_s=0.3)
    token = make_token(iss=settings.jwt_issuer)
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        started = time.perf_counter()
        response = client.get("/api/me", headers=bearer(token))
        elapsed = time.perf_counter() - started
    proxies = {k: bool(v) for k, v in urllib.request.getproxies().items()}
    warnings.warn(
        f"TD-017 timing: total={elapsed:.3f}s proxies={proxies} steps: {' | '.join(log)}",
        stacklevel=1,
    )
    assert_error_shape(response, 503, "service_unavailable")
    assert elapsed < 3


def test_every_api_route_requires_auth(client: TestClient) -> None:
    paths = client.app.openapi()["paths"]  # type: ignore[attr-defined]
    api_operations = [
        (method, path) for path, ops in paths.items() if path.startswith("/api") for method in ops
    ]
    assert api_operations
    for method, path in api_operations:
        response = client.request(method.upper(), path.replace("{", "").replace("}", ""))
        assert_error_shape(response, 401, "unauthorized")


def test_missing_is_anonymous_claim_fails_closed_as_guest(
    client: TestClient, private_key: ec.EllipticCurvePrivateKey
) -> None:
    payload = {
        "sub": str(uuid.uuid4()),
        "aud": "authenticated",
        "iss": make_settings().jwt_issuer,
        "exp": int(time.time()) + 300,
    }
    token = jwt.encode(payload, private_key, algorithm="ES256", headers={"kid": "test-key-1"})
    response = client.get("/api/me", headers=bearer(token))
    assert response.status_code == 200
    assert response.json()["is_anonymous"] is True
    assert response.json()["usage"]["uploads_limit"] == 0


def test_rs256_header_against_ec_key_rejected(client: TestClient, make_token: TokenFactory) -> None:
    from cryptography.hazmat.primitives.asymmetric import rsa

    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = make_token(key=rsa_key, algorithm="RS256")  # kid points at the EC key
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_hs256_signed_with_public_jwk_rejected(
    jwks_endpoint: FakeJwksEndpoint, make_token: TokenFactory, jwks: dict[str, object]
) -> None:
    import json

    app = create_app(make_settings(supabase_jwt_secret="legacy-test-secret-at-least-32-bytes!"))
    import base64
    import hashlib
    import hmac

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    # Classic key confusion: HMAC-sign with the public key text. PyJWT will not sign this,
    # so the token is built by hand.
    public_jwk_text = json.dumps(jwks["keys"][0]).encode()  # type: ignore[index]
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": "test-key-1"}).encode())
    claims = {
        "sub": str(uuid.uuid4()),
        "aud": "authenticated",
        "iss": make_settings().jwt_issuer,
        "exp": int(time.time()) + 300,
        "is_anonymous": False,
    }
    body = b64(json.dumps(claims).encode())
    signature = hmac.new(public_jwk_text, f"{header}.{body}".encode(), hashlib.sha256).digest()
    token = f"{header}.{body}.{b64(signature)}"
    with TestClient(app) as client:
        assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def _token_with_header(header: dict[str, object]) -> str:
    """A token with an arbitrary (possibly malformed) header; the signature is never checked."""
    import base64
    import json

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    claims = {"sub": str(uuid.uuid4()), "aud": "authenticated", "exp": int(time.time()) + 60}
    return f"{b64(json.dumps(header).encode())}.{b64(json.dumps(claims).encode())}.c2ln"


@pytest.mark.parametrize("alg", [["ES256"], {"a": 1}, 256, None, True])
def test_non_string_alg_is_unauthorized(client: TestClient, alg: object) -> None:
    token = _token_with_header({"alg": alg, "kid": "test-key-1", "typ": "JWT"})
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


@pytest.mark.parametrize("kid", [["test-key-1"], {"a": 1}, 1, None, True, ""])
def test_non_string_kid_is_unauthorized(client: TestClient, kid: object) -> None:
    token = _token_with_header({"alg": "ES256", "kid": kid, "typ": "JWT"})
    assert_error_shape(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


_TD017_PROBE = """
import socket, ssl, sys, time, urllib.request
t0 = time.perf_counter(); ssl.create_default_context(); t1 = time.perf_counter()
urllib.request.build_opener(); t2 = time.perf_counter()
port = int(sys.argv[1])
try:
    urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=0.3)
except Exception as exc:
    err = type(exc).__name__
t3 = time.perf_counter()
print(f"ctx={t1 - t0:.3f} opener={t2 - t1:.3f} fetch={t3 - t2:.3f}")
"""


def test_td017_cold_process_probe(silent_server: SilentServer) -> None:
    """TEMPORARY (TD-017 diagnosis): cold-process cost of the SSL context and a fetch."""
    import subprocess
    import sys
    import warnings

    samples = []
    for _ in range(8):
        out = subprocess.run(  # noqa: S603 - fixed argv, temporary probe
            [sys.executable, "-I", "-c", _TD017_PROBE, str(silent_server.port)],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        samples.append(out.stdout.strip())
    warnings.warn("TD-017 cold probe: " + " || ".join(samples), stacklevel=1)
