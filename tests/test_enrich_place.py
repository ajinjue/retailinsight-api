"""The business country and region as holidays codes (app/preparation/enrich/place.py): exact
matches only, never a guess."""

from __future__ import annotations

import pytest

from app.preparation.enrich.place import (
    Place,
    accepted_regions,
    normalised,
    place_label,
    region_name,
    resolve,
)


@pytest.mark.parametrize(
    ("country", "region", "codes"),
    [
        ("Canada", "Ontario", ("CA", "ON")),
        ("canada", "ontario", ("CA", "ON")),
        ("  CANADA ", " Ontario  ", ("CA", "ON")),
        ("CA", "ON", ("CA", "ON")),
        ("ca", "qc", ("CA", "QC")),
        ("Canada", "Québec", ("CA", "QC")),
        ("Canada", "Quebec", ("CA", "QC")),
        ("Canada", "Colombie-Britannique", ("CA", "BC")),
        ("Canada", "British Columbia", ("CA", "BC")),
        ("United States", "California", ("US", "CA")),
        ("USA", "NY", ("US", "NY")),
        ("U.S.A.", "Texas", ("US", "TX")),
        ("États-Unis", "", ("US", None)),
        ("Etats-Unis", None, ("US", None)),
        ("United Kingdom", "Scotland", ("GB", "SCT")),
        ("UK", "", ("GB", None)),
        ("Royaume-Uni", None, ("GB", None)),
        ("France", None, ("FR", None)),
        ("Allemagne", None, ("DE", None)),
    ],
)
def test_names_codes_and_aliases_in_english_and_french(
    country: str, region: str | None, codes: tuple[str, str | None]
) -> None:
    found = resolve(country, region)
    assert found.problem is None
    assert found.place is not None and found.place.codes() == codes


@pytest.mark.parametrize("country", [None, "", "   ", "-"])
def test_a_missing_country_is_never_guessed(country: str | None) -> None:
    assert resolve(country, "Ontario") == resolve(country, None)
    assert resolve(country, None).problem == "country_missing"
    assert resolve(country, None).place is None


@pytest.mark.parametrize(
    "country",
    ["Kanada", "Canda", "Ontario", "North America", "Canada Ontario", "CAN", "Narnia", "EU"],
)
def test_an_unknown_or_misspelt_country_is_never_guessed(country: str) -> None:
    found = resolve(country, None)
    assert (found.place, found.problem) == (None, "country_unknown")


def test_an_unknown_region_is_refused_with_the_accepted_names() -> None:
    found = resolve("Canada", "Atlantis")
    assert (found.place, found.problem, found.country) == (None, "region_unknown", "CA")
    names = accepted_regions("CA", "en-CA")
    assert "Ontario" in names and "Quebec" in names and len(names) == 13
    assert "Québec" in accepted_regions("CA", "fr-CA")


def test_a_missing_region_means_national_holidays_only() -> None:
    found = resolve("Canada", None)
    assert found.place == Place("CA", None)
    assert not found.place.region_ignored


def test_a_region_for_a_country_without_regions_is_ignored_and_said() -> None:
    found = resolve("Ireland", "Dublin")
    assert found.place == Place("IE", None, region_ignored=True)


def test_codes_not_text_decide_equality() -> None:
    assert resolve("canada", "ontario").place == resolve("Canada", "ON").place


def test_normalised_text() -> None:
    assert normalised(" Québec ") == "quebec"
    assert normalised("U.S.A.") == "usa"
    assert normalised("Colombie-Britannique") == "colombie britannique"


def test_place_labels_in_english_and_french() -> None:
    assert place_label("CA", "ON") == "Canada, Ontario"
    assert place_label("CA", "QC", "fr-CA") == "Canada, Québec"
    assert place_label("CA", None, "fr-CA") == "Canada"
    assert region_name("CA", "BC", "fr-CA") == "Colombie-Britannique"
    assert place_label("US", None, "fr-CA") == "États-Unis"
