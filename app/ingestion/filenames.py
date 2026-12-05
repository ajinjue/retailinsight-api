"""Safe file and dataset names from an untrusted upload file name.

The stored original_filename is the base name with control characters and path separators
removed (control, zero-width and bidi characters too), trimmed
to 255 characters. The dataset name is its stem, trimmed to 200 characters. The
extension used in storage keys comes from the allowlist, never from these strings.
"""

from __future__ import annotations

import unicodedata

MAX_FILENAME = 255
MAX_DATASET_NAME = 200
FALLBACK_FILENAME = "upload"
FALLBACK_DATASET_NAME = "Untitled dataset"


def _strip_controls(text: str) -> str:
    # Control and invisible format characters (zero-width, bidi overrides that reverse text).
    return "".join(ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cf"))


def base_name(raw: str | None) -> str:
    """The last path component of a client-supplied name (both separator styles)."""
    if not raw:
        return ""
    return raw.replace("\\", "/").rsplit("/", 1)[-1]


def safe_filename(raw: str | None) -> str:
    cleaned = _strip_controls(base_name(raw)).replace("/", "").replace("\\", "").strip()
    cleaned = cleaned[:MAX_FILENAME].strip()
    return cleaned or FALLBACK_FILENAME


def dataset_name(filename: str) -> str:
    """The stem of an already safe file name (a leading dot is part of the name)."""
    stem = filename.rsplit(".", 1)[0] if filename.rfind(".") > 0 else filename
    stem = stem[:MAX_DATASET_NAME].strip()
    return stem or FALLBACK_DATASET_NAME


def extension_of(raw: str | None) -> str:
    """The lower-case final suffix of the base name, without the dot ('' when there is none)."""
    name = base_name(raw).strip()
    dot = name.rfind(".")
    return name[dot + 1 :].lower() if dot > 0 else ""
