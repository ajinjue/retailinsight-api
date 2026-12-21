"""CORS: exact origins only, bearer tokens only (no credentials)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tests.conftest import ALLOWED_ORIGIN, make_settings

PREFLIGHT = {
    "Access-Control-Request-Method": "GET",
    "Access-Control-Request-Headers": "Authorization, Content-Type",
}


def test_allowed_origin_preflight(client: TestClient) -> None:
    response = client.options("/api/me", headers={"Origin": ALLOWED_ORIGIN, **PREFLIGHT})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    allowed = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed
    assert "content-type" in allowed
    assert "access-control-allow-credentials" not in response.headers


def test_allowed_origin_simple_request_exposes_request_id(client: TestClient) -> None:
    response = client.get("/health", headers={"Origin": ALLOWED_ORIGIN})
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert "x-request-id" in response.headers["access-control-expose-headers"].lower()


def test_error_responses_carry_cors_headers(client: TestClient) -> None:
    response = client.get("/api/me", headers={"Origin": ALLOWED_ORIGIN})
    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN


@pytest.mark.parametrize(
    "origin",
    ["https://evil.example", "https://retailinsight.lovable.app.evil.example", "null"],
)
def test_disallowed_origin(client: TestClient, origin: str) -> None:
    preflight = client.options("/api/me", headers={"Origin": origin, **PREFLIGHT})
    assert preflight.status_code == 400
    assert "access-control-allow-origin" not in preflight.headers
    simple = client.get("/health", headers={"Origin": origin})
    assert "access-control-allow-origin" not in simple.headers


def test_disallowed_request_header(client: TestClient) -> None:
    headers = {
        "Origin": ALLOWED_ORIGIN,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "X-Custom",
    }
    assert client.options("/api/me", headers=headers).status_code == 400


@pytest.mark.parametrize(
    "origins",
    [
        "*",
        "https://*.lovable.app",
        "https://app.lovable.app/",
        "https://app.lovable.app/path",
        "http://app.lovable.app",
        "app.lovable.app",
        "",
    ],
)
def test_settings_reject_non_exact_origins(origins: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(cors_origins=origins)


@pytest.mark.parametrize("method", ["TRACE", "CONNECT"])
def test_disallowed_method_preflight(client: TestClient, method: str) -> None:
    headers = {"Origin": ALLOWED_ORIGIN, "Access-Control-Request-Method": method}
    assert client.options("/api/me", headers=headers).status_code == 400


def test_the_website_may_rate_an_answer(client: TestClient) -> None:
    response = client.options(
        "/api/runs/00000000-0000-0000-0000-000000000000/feedback",
        headers={**PREFLIGHT, "Origin": ALLOWED_ORIGIN, "Access-Control-Request-Method": "PUT"},
    )
    assert response.status_code == 200
    assert "PUT" in response.headers["access-control-allow-methods"]


def test_the_website_reads_the_export_row_counts(client: TestClient) -> None:
    response = client.get(
        "/api/runs/00000000-0000-0000-0000-000000000000/export.csv",
        headers={"Origin": ALLOWED_ORIGIN},
    )  # 401 without a token; the CORS headers are on every response
    exposed = response.headers["access-control-expose-headers"].lower()
    assert "x-rows-shown" in exposed and "x-rows-total" in exposed


def test_the_website_reads_the_export_file_name(client: TestClient) -> None:
    response = client.get(
        "/api/runs/00000000-0000-0000-0000-000000000000/export.csv",
        headers={"Origin": ALLOWED_ORIGIN},
    )  # 401 without a token; the CORS headers are on every response
    exposed = [h.strip() for h in response.headers["access-control-expose-headers"].split(",")]
    assert "content-disposition" in [h.lower() for h in exposed]


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_the_website_may_rename_and_delete(client: TestClient, method: str) -> None:
    response = client.options(
        "/api/conversations/00000000-0000-0000-0000-000000000000",
        headers={**PREFLIGHT, "Origin": ALLOWED_ORIGIN, "Access-Control-Request-Method": method},
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert method in response.headers["access-control-allow-methods"]
