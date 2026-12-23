"""The business country and region (free text in the profile) as codes of the offline holidays
package, never guessed (PRD 10.8, owner decision 2026-12-22).

Both texts are normalised (accents removed, case folded, punctuation and repeated spaces
collapsed) and must then equal, exactly:
- the country: an ISO alpha-2 code, Babel's English or French name of a territory, or one of
  a few reviewed aliases ("USA", "UK", "Great Britain"); and the holidays package must
  support it;
- the region: one of the package's subdivision codes for that country, or one of its own
  subdivision names (English and French, for example "Ontario", "Québec").
A text that matches nothing, or more than one country, is not recognised and the user is told
what to fix. A missing region means national holidays only, said in the preview and the
answers. Comparisons (a stale calendar column) use the resolved codes, never the typed text.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

import holidays
from babel import Locale

PlaceProblem = Literal["country_missing", "country_unknown", "region_unknown"]
_ALIASES = {
    "usa": "US",
    "us": "US",
    "united states of america": "US",
    "uk": "GB",
    "great britain": "GB",
}
_PUNCTUATION = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")


def normalised(text: str) -> str:
    """Accents removed, case folded, punctuation dropped and spaces collapsed:
    "Québec" -> "quebec", "U.S.A." -> "usa", "Colombie-Britannique" -> "colombie britannique"."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    without_dots = plain.replace(".", "")
    return _SPACES.sub(" ", _PUNCTUATION.sub(" ", without_dots)).strip()


def supported_countries() -> frozenset[str]:
    return _supported()


@functools.cache
def _supported() -> frozenset[str]:
    """Alpha-2 codes the package supports that are ISO territories (the package also accepts
    a few non-ISO codes such as "UK", which would make "UK" name two countries)."""
    territories = Locale("en").territories
    return frozenset(
        c for c in holidays.list_supported_countries() if len(c) == 2 and c in territories
    )


@functools.cache
def _country_names() -> dict[str, frozenset[str]]:
    """Normalised text -> the alpha-2 codes it names (several: ambiguous, never chosen)."""
    found: dict[str, set[str]] = {}
    supported = _supported()
    for code in supported:
        found.setdefault(normalised(code), set()).add(code)
    for language in ("en", "fr"):
        for code, name in Locale(language).territories.items():
            if code in supported:
                found.setdefault(normalised(name), set()).add(code)
    for alias, code in _ALIASES.items():
        found.setdefault(alias, set()).add(code)
    return {k: frozenset(v) for k, v in found.items()}


@functools.cache
def _region_names(country: str) -> dict[str, frozenset[str]]:
    entity = holidays.country_holidays(country)
    found: dict[str, set[str]] = {}
    for code in entity.subdivisions:
        found.setdefault(normalised(code), set()).add(code)
    for name, code in (getattr(entity, "subdivisions_aliases", None) or {}).items():
        found.setdefault(normalised(name), set()).add(code)
    return {k: frozenset(v) for k, v in found.items()}


def has_regions(country: str) -> bool:
    return bool(holidays.country_holidays(country).subdivisions)


def country_name(code: str, locale: str) -> str:
    language = "fr" if locale.startswith("fr") else "en"
    return str(Locale(language).territories.get(code, code))


def region_name(country: str, code: str, locale: str) -> str:
    """The package's own name of a subdivision in the locale's language (French when it has
    one), else the code."""
    aliases = getattr(holidays.country_holidays(country), "subdivisions_aliases", None) or {}
    names = [name for name, c in aliases.items() if c == code]
    if not names:
        return code
    if locale.startswith("fr") and len(names) > 1:
        # The package lists the English name first, then the French one ("Quebec", "Québec").
        return str(names[-1])
    return str(names[0])


def place_label(country: str, region: str | None, locale: str = "en-CA") -> str:
    """ "Canada, Ontario" ("Canada, Québec" in French); the country alone without a region."""
    name = country_name(country, locale)
    if region is None:
        return name
    return f"{name}, {region_name(country, region, locale)}"


@dataclass(frozen=True)
class Place:
    """A resolved place: country code, region code (None: national holidays only) and why a
    region given in the profile was not used (the country has no regions in the package)."""

    country: str
    region: str | None
    region_ignored: bool = False

    def codes(self) -> tuple[str, str | None]:
        return self.country, self.region


@dataclass(frozen=True)
class Resolution:
    place: Place | None
    problem: PlaceProblem | None = None
    country: str | None = None  # region_unknown: the recognised country, for the message


def resolve(country: str | None, region: str | None) -> Resolution:
    """The profile's country and region as codes; a problem instead when the country is
    missing or not recognised, or a region is given but not recognised."""
    key = normalised(country or "")
    if not key:
        return Resolution(None, "country_missing")
    codes = _country_names().get(key, frozenset())
    if len(codes) != 1:
        return Resolution(None, "country_unknown")
    (code,) = codes
    region_key = normalised(region or "")
    if not region_key:
        return Resolution(Place(code, None))
    if not has_regions(code):
        return Resolution(Place(code, None, region_ignored=True))
    regions = _region_names(code).get(region_key, frozenset())
    if len(regions) != 1:
        return Resolution(None, "region_unknown", code)
    return Resolution(Place(code, next(iter(regions))))


def accepted_regions(country: str, locale: str) -> list[str]:
    """The region names a user may type for a country, for the "not recognised" message."""
    entity = holidays.country_holidays(country)
    return sorted({region_name(country, code, locale) for code in entity.subdivisions})
