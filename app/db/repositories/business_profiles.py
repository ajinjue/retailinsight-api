"""The business settings (time zone, locale, currency) an analysis of a dataset uses.

They come from the dataset owner's business profile (public.business_profiles, one per user):
for a demo dataset that is the demo account's profile, so every visitor sees the demo in the
same locale and currency. The read is scoped like every dataset read: the user's own dataset or
a demo dataset. Without a profile (or for a dataset the user may not read) the database
defaults apply.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import get_args
from uuid import UUID

import psycopg

from app.schemas.analysis import BusinessLocale

_SETTINGS_SQL = (
    "select bp.timezone, bp.locale, bp.currency"
    " from public.datasets d"
    " join public.business_profiles bp on bp.user_id = d.user_id"
    " where d.id = %s and (d.user_id = %s or d.is_demo)"
)
_LOCALES: frozenset[str] = frozenset(get_args(BusinessLocale))


@dataclass(frozen=True)
class BusinessSettings:
    time_zone: str
    locale: BusinessLocale
    currency: str


# The column defaults of business_profiles in db/migrations/001_initial.sql.
DEFAULT_BUSINESS_SETTINGS = BusinessSettings("America/Toronto", "en-CA", "CAD")


def get_business_settings(
    conn: psycopg.Connection, *, user_id: UUID, dataset_id: UUID
) -> BusinessSettings:
    row = conn.execute(_SETTINGS_SQL, (dataset_id, user_id)).fetchone()
    if row is None:
        return DEFAULT_BUSINESS_SETTINGS
    time_zone, locale, currency = row
    if locale not in _LOCALES:  # pragma: no cover - the column check allows only these
        locale = DEFAULT_BUSINESS_SETTINGS.locale
    return BusinessSettings(time_zone=time_zone, locale=locale, currency=str(currency).strip())
