"""The business settings (time zone, locale, currency, country and region) an analysis or a
preparation of a dataset uses.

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
    "select bp.timezone, bp.locale, bp.currency, bp.country, bp.region"
    " from public.datasets d"
    " join public.business_profiles bp on bp.user_id = d.user_id"
    " where d.id = %s and (d.user_id = %s or d.is_demo)"
)
_PROFILE_SQL = (
    "select bp.business_name, bp.business_type, bp.industry, bp.sales_channels, bp.country,"
    " bp.region, bp.currency, bp.locale, bp.timezone, bp.product_categories, bp.goals"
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
    # Free text from the browser (untrusted): only ever resolved to holidays codes
    # (app/preparation/enrich/place.py), never shown or sent to Claude from here.
    country: str | None = None
    region: str | None = None


# The column defaults of business_profiles in db/migrations/001_initial.sql.
DEFAULT_BUSINESS_SETTINGS = BusinessSettings("America/Toronto", "en-CA", "CAD")


def get_business_settings(
    conn: psycopg.Connection, *, user_id: UUID, dataset_id: UUID
) -> BusinessSettings:
    row = conn.execute(_SETTINGS_SQL, (dataset_id, user_id)).fetchone()
    if row is None:
        return DEFAULT_BUSINESS_SETTINGS
    time_zone, locale, currency, country, region = row
    if locale not in _LOCALES:  # pragma: no cover - the column check allows only these
        locale = DEFAULT_BUSINESS_SETTINGS.locale
    return BusinessSettings(
        time_zone=time_zone,
        locale=locale,
        currency=str(currency).strip(),
        country=country,
        region=region,
    )


@dataclass(frozen=True)
class ProfileText:
    """The whole profile of the dataset's owner, for the routing context. Every field is
    untrusted text (the browser writes it); app/ai/context.py caps and escapes it."""

    business_name: str | None
    business_type: str | None
    industry: str | None
    sales_channels: tuple[str, ...]
    country: str | None
    region: str | None
    currency: str
    locale: str
    time_zone: str
    product_categories: tuple[str, ...]
    goals: str | None


def get_business_profile(
    conn: psycopg.Connection, *, user_id: UUID, dataset_id: UUID
) -> ProfileText | None:
    """The profile of the dataset's owner (the demo account's for a demo dataset, never the
    visitor's); None without a profile or for a dataset the user may not read."""
    row = conn.execute(_PROFILE_SQL, (dataset_id, user_id)).fetchone()
    if row is None:
        return None
    return ProfileText(
        business_name=row[0],
        business_type=row[1],
        industry=row[2],
        sales_channels=tuple(row[3] or ()),
        country=row[4],
        region=row[5],
        currency=str(row[6]).strip(),
        locale=row[7],
        time_zone=row[8],
        product_categories=tuple(row[9] or ()),
        goals=row[10],
    )
