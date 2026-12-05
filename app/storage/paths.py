"""Object keys in the private bucket: "/"-joined strings, never pathlib paths.

Every key starts with datasets/{user_id}/{dataset_id}/. The ids are UUIDs and the extension comes
from the upload allowlist, so no part of a key is taken from user input.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

StoredExtension = Literal["csv", "tsv", "xlsx"]


def dataset_prefix(user_id: UUID, dataset_id: UUID) -> str:
    return "/".join(("datasets", str(user_id), str(dataset_id))) + "/"


def original_key(user_id: UUID, dataset_id: UUID, extension: StoredExtension) -> str:
    return f"{dataset_prefix(user_id, dataset_id)}original.{extension}"


def parquet_key(user_id: UUID, dataset_id: UUID, version_no: int) -> str:
    if version_no < 1:
        raise ValueError("version numbers start at 1")
    return f"{dataset_prefix(user_id, dataset_id)}v{version_no}.parquet"
