"""app/storage: object keys and the Supabase Storage client's failure paths (Storage is mocked)."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from app.storage import (
    StorageClient,
    StorageError,
    StorageObjectMissingError,
    dataset_prefix,
    original_key,
    parquet_key,
)
from tests.conftest import make_settings

USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
DATASET = uuid.UUID("22222222-2222-2222-2222-222222222222")


def test_keys_are_slash_joined_on_every_os() -> None:
    assert dataset_prefix(USER, DATASET) == f"datasets/{USER}/{DATASET}/"
    assert original_key(USER, DATASET, "xlsx") == f"datasets/{USER}/{DATASET}/original.xlsx"
    assert parquet_key(USER, DATASET, 1) == f"datasets/{USER}/{DATASET}/v1.parquet"
    assert "\\" not in original_key(USER, DATASET, "csv")
    with pytest.raises(ValueError, match="start at 1"):
        parquet_key(USER, DATASET, 0)


def client_with(handler: httpx.MockTransport, key: str = "sb_secret_test") -> StorageClient:
    return StorageClient(make_settings(supabase_secret_key=key), transport=handler)


def test_new_secret_key_goes_only_in_the_apikey_header() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    client_with(httpx.MockTransport(handle)).upload("a/b.csv", b"x", "text/csv")
    request = seen[0]
    assert request.headers["apikey"] == "sb_secret_test"
    assert "authorization" not in request.headers
    assert request.headers["x-upsert"] == "false"
    assert request.url.path == "/storage/v1/object/datasets/a/b.csv"


def test_legacy_jwt_key_is_also_the_bearer_token() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"data")

    assert client_with(httpx.MockTransport(handle), key="eyJlegacy").download("k") == b"data"
    assert seen[0].headers["authorization"] == "Bearer eyJlegacy"


def test_delete_sends_the_keys_and_accepts_missing_objects() -> None:
    bodies: list[object] = []

    def handle(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(404)

    client_with(httpx.MockTransport(handle)).delete(["b", "a", "a"])
    assert bodies == [{"prefixes": ["a", "b"]}]


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("slow"),
        httpx.ConnectTimeout("slow"),
        httpx.ConnectError("refused"),
    ],
)
def test_transport_failures_raise_storage_error(failure: Exception) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise failure

    client = client_with(httpx.MockTransport(handle))
    with pytest.raises(StorageError) as caught:
        client.upload("k", b"x", "text/csv")
    assert caught.value.status_code == 503
    assert caught.value.code == "service_unavailable"


@pytest.mark.parametrize("status", [400, 409, 500, 503])
def test_unexpected_statuses_raise_storage_error(status: int) -> None:
    client = client_with(httpx.MockTransport(lambda _: httpx.Response(status)))
    with pytest.raises(StorageError):
        client.upload("k", b"x", "text/csv")
    with pytest.raises(StorageError):
        client.download("k")
    if status != 404:
        with pytest.raises(StorageError):
            client.delete(["k"])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404),
        # The older Storage API answers a missing object with HTTP 400 and statusCode "404".
        httpx.Response(400, json={"statusCode": "404", "error": "not_found"}),
    ],
)
def test_download_of_a_missing_object_is_not_found(
    response: httpx.Response, caplog: pytest.LogCaptureFixture
) -> None:
    client = client_with(httpx.MockTransport(lambda _: response))
    with caplog.at_level("WARNING"), pytest.raises(StorageObjectMissingError) as caught:
        client.download("k")
    assert caught.value.status_code == 404
    assert caught.value.code == "not_found"
    assert not isinstance(caught.value, StorageError)
    assert any("no object" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, content=b"not json"),
        httpx.Response(400, json=["a list"]),
        httpx.Response(400, json={"statusCode": "400"}),
        # A missing bucket is an outage to retry, not a missing object.
        httpx.Response(400, json={"statusCode": "404", "error": "Bucket not found"}),
    ],
)
def test_other_400_downloads_stay_storage_errors(response: httpx.Response) -> None:
    client = client_with(httpx.MockTransport(lambda _: response))
    with pytest.raises(StorageError):
        client.download("k")


def test_timeout_is_explicit() -> None:
    client = StorageClient(make_settings(http_timeout_s=1.5))
    assert client._timeout == httpx.Timeout(1.5)
