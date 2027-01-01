"""Which Supabase project an address names (TD-117).

Shared by the settings check (app/config.py: in production, DATABASE_URL and SUPABASE_URL must
name the same project) and scripts/seed_demo.py. Only the project ref ever leaves these
functions: never the connection string, its user's password or any other part of it.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import psycopg
from psycopg.conninfo import conninfo_to_dict

# The shape of a real Supabase project ref (20 lowercase letters). Used to decide whether a ref
# read from DATABASE_URL may be printed: anything else could hold part of a mistyped password.
PROJECT_REF = re.compile(r"[a-z]{20}")
SUPABASE_SUFFIX = ".supabase.co"
POOLER_SUFFIX = ".pooler.supabase.com"
POOLER_USER_PREFIX = "postgres."
DIRECT_HOST_PREFIX = "db."


def _single_label(ref: str) -> str | None:
    """A project ref is one non-empty DNS label."""
    return ref if ref and "." not in ref else None


def ref_from_supabase_url(url: str) -> str | None:
    """The ref of https://<ref>.supabase.co, or None for any other address."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return None
    if parts.scheme != "https" or not host.endswith(SUPABASE_SUFFIX):
        return None
    return _single_label(host.removesuffix(SUPABASE_SUFFIX))


def ref_from_database_url(conninfo: str) -> str | None:
    """The ref named by a connection string (URI or key=value form), or None.

    - Supabase pooler (transaction or session): user postgres.<ref> at a *.pooler.supabase.com
      host.
    - Direct address: host db.<ref>.supabase.co (any user).
    Anything else, or a string that cannot be read, is None. Never raises.
    """
    try:
        info = conninfo_to_dict(conninfo)
    except (psycopg.ProgrammingError, ValueError):
        return None
    user, host = str(info.get("user") or ""), str(info.get("host") or "").lower()
    if user.startswith(POOLER_USER_PREFIX) and host.endswith(POOLER_SUFFIX):
        return _single_label(user.removeprefix(POOLER_USER_PREFIX))
    if host.startswith(DIRECT_HOST_PREFIX) and host.endswith(SUPABASE_SUFFIX):
        return _single_label(host.removeprefix(DIRECT_HOST_PREFIX).removesuffix(SUPABASE_SUFFIX))
    return None
