"""Category spelling variants shared by the profile warning and the merge step."""

from __future__ import annotations

from collections import Counter

from app.preparation.variants import VariantGroup, variant_groups


def groups(counts: dict[str, int]) -> list[VariantGroup]:
    return variant_groups(Counter(counts))


def test_case_spacing_and_ampersand_variants_join_the_most_frequent_spelling() -> None:
    found = groups({"Home & Kitchen": 50, "home & kitchen": 3, "Home and Kitchen": 4, "Toys": 9})
    assert found == [VariantGroup("Home & Kitchen", ["home & kitchen", "Home and Kitchen"])]


def test_accents_are_folded() -> None:
    found = groups({"Café": 10, "Cafe": 2, "CAFÉ ": 1, "Épicerie": 4, "epicerie": 1})
    assert found == [
        VariantGroup("Café", ["Cafe", "CAFÉ "]),
        VariantGroup("Épicerie", ["epicerie"]),
    ]


def test_an_abbreviation_joins_the_one_value_it_starts() -> None:
    assert groups({"Electronics": 9, "Elec.": 2}) == [VariantGroup("Electronics", ["Elec."])]
    assert groups({"Electronics": 9, "Electrical": 5, "Elec.": 2}) == []  # two candidates
    assert groups({"Ab.": 1, "Abc": 3}) == []  # stem shorter than three characters


def test_ties_pick_the_greater_spelling() -> None:
    assert groups({"apparel": 2, "Apparel": 2}) == [VariantGroup("apparel", ["Apparel"])]
