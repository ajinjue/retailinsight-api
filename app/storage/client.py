"""Supabase Storage REST client (httpx, explicit timeout, secret key server-side only).

New secret keys (sb_secret_...) are sent only in the apikey header: the gateway swaps in a
service-role JWT. A legacy service_role JWT key is also sent as the bearer token, as Storage
expects. Every failure (transport error, timeout, unexpected status) raises StorageError, which
is a ServiceUnavailableError, so the API answers 503 in the Appendix C shape. A download of an
object that does not exist raises StorageObjectMissingError instead (404 not_found): retrying
cannot help, so it must not look retryable.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

import httpx

from app.config import Settings
from app.errors import NotFoundError, ServiceUnavailableError

logger = logging.getLogger(__name__)

_DELETE_BATCH = 100


class StorageError(ServiceUnavailableError):
    """Storage is unreachable, too slow or refused the request."""

    message = "File storage is temporarily unavailable. Please try again shortly."


class StorageObjectMissingError(NotFoundError):
    """The object does not exist (for example a ready dataset whose file was removed)."""


def _is_missing(response: httpx.Response) -> bool:
    """404, or the older Storage API's HTTP 400 with a JSON body whose statusCode is "404"."""
    if response.status_code == 404:
        return True
    if response.status_code != 400:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    if not isinstance(body, dict) or str(body.get("statusCode")) != "404":
        return False
    # "Bucket not found" is a configuration outage (503), not a missing object.
    detail = f"{body.get('error', '')} {body.get('message', '')}".casefold()
    return "bucket" not in detail


class StorageClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self._base = f"{settings.supabase_url}/storage/v1"
        self._bucket = quote(settings.storage_bucket, safe="")
        key = settings.supabase_secret_key.get_secret_value()
        headers = {"apikey": key}
        if key.startswith("eyJ"):  # a legacy JWT key: Storage reads the role from the bearer
            headers["Authorization"] = f"Bearer {key}"
        self._headers = headers
        self._timeout = httpx.Timeout(settings.http_timeout_s)
        self._transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(
            headers=self._headers,
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        )

    def _object_url(self, key: str) -> str:
        return f"{self._base}/object/{self._bucket}/{quote(key, safe='/')}"

    def _request(self, operation: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            with self._client() as client:
                return client.request(method, url, **kwargs)
        except httpx.TimeoutException as exc:
            logger.warning("storage %s timed out", operation)
            raise StorageError from exc
        except httpx.HTTPError as exc:
            logger.warning("storage %s failed: %s", operation, type(exc).__name__)
            raise StorageError from exc

    def upload(self, key: str, data: bytes, content_type: str) -> None:
        """Create the object; an existing object is never overwritten."""
        response = self._request(
            "upload",
            "POST",
            self._object_url(key),
            content=data,
            headers={"Content-Type": content_type, "x-upsert": "false"},
        )
        if response.status_code not in (200, 201):
            logger.warning("storage upload returned HTTP %s", response.status_code)
            raise StorageError

    def download(self, key: str) -> bytes:
        response = self._request("download", "GET", self._object_url(key))
        if _is_missing(response):
            logger.warning("storage download found no object (HTTP %s)", response.status_code)
            raise StorageObjectMissingError
        if response.status_code != 200:
            logger.warning("storage download returned HTTP %s", response.status_code)
            raise StorageError
        return response.content

    def delete(self, keys: Sequence[str]) -> None:
        """Remove the objects; keys that do not exist count as removed."""
        unique = sorted(set(keys))
        for start in range(0, len(unique), _DELETE_BATCH):
            batch = unique[start : start + _DELETE_BATCH]
            response = self._request(
                "delete", "DELETE", f"{self._base}/object/{self._bucket}", json={"prefixes": batch}
            )
            if response.status_code not in (200, 204, 404):
                logger.warning("storage delete returned HTTP %s", response.status_code)
                raise StorageError
