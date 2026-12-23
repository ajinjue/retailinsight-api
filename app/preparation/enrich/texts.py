"""The enrichment messages users see, in the business locale's language (English or French).
Numbers and dates in them are formatted by app/presentation/format.py; the profile's own
country and region text is never repeated (it is untrusted), only the names resolved from the
holidays package and Babel."""

from __future__ import annotations

from app.presentation.format import format_count

_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "no_date_column": (
            "Confirm one date column in Columns first: date parts and holidays are read from it."
        ),
        "no_dated_rows": "No row has a date, so there is nothing to add.",
        "dates_out_of_range": (
            "Holidays can be added for dates from 1901 to 2099 spanning at most 30 years; "
            "your dates run from {first} to {last}."
        ),
        "country_missing": (
            "Add your business country in Business profile (for example Canada) to add "
            "holiday features."
        ),
        "country_unknown": (
            "The country in Business profile is not recognised. Write the country's name in "
            "full (for example Canada or France) to add holiday features."
        ),
        "region_unknown": (
            "The province or state in Business profile is not recognised for {country}. Use "
            "one of: {regions}; or leave it empty to use national holidays only."
        ),
        "too_many_columns": (
            "Adding these columns would give {count} columns; the limit is {limit}. Nothing "
            "was changed."
        ),
        "too_many_cells": (
            "Adding these columns would give {count} cells (rows × columns); the limit is "
            "{limit}. Nothing was changed."
        ),
        "national_only": (
            "National holidays for {country} only; add your province or state in Business "
            "profile to include regional holidays."
        ),
        "region_ignored": (
            "The holidays data has no regional holidays for {country}, so national holidays "
            "are used."
        ),
        "no_season": (
            "Season is not added: {country} is not on the list of countries with four "
            "temperate seasons."
        ),
        "renamed": "{output} is added as {name}: your file already has a column called {output}.",
        "holiday_changes": "With holidays {version}, {count} flagged days changed: {changes}.",
        "holiday_changes.one": "With holidays {version}, 1 flagged day changed: {changes}.",
        "change.added": "{date} added ({name})",
        "change.removed": "{date} removed ({name})",
        "change.renamed": "{date} renamed ({name})",
        "removed": (
            "{columns} removed: the date column they were read from is gone or no longer "
            "holds dates."
        ),
        "removed.one": (
            "{columns} removed: the date column it was read from is gone or no longer holds dates."
        ),
        "derived_step": "{columns} are added by Enrich: change them by running Enrich again.",
        "derived_step.one": "{columns} is added by Enrich: change it by running Enrich again.",
    },
    "fr": {
        "no_date_column": (
            "Confirmez d'abord une colonne de dates dans Colonnes : les parties de date et "
            "les jours fériés en sont tirés."
        ),
        "no_dated_rows": "Aucune ligne n'a de date : il n'y a rien à ajouter.",
        "dates_out_of_range": (
            "Les jours fériés peuvent être ajoutés pour des dates de 1901 à 2099 sur au plus "
            "30 ans; vos dates vont de {first} à {last}."
        ),
        "country_missing": (
            "Ajoutez le pays de votre entreprise dans le profil d'entreprise (par exemple "
            "Canada) pour ajouter les jours fériés."
        ),
        "country_unknown": (
            "Le pays du profil d'entreprise n'est pas reconnu. Écrivez le nom du pays en "
            "entier (par exemple Canada ou France) pour ajouter les jours fériés."
        ),
        "region_unknown": (
            "La province ou l'État du profil d'entreprise n'est pas reconnu (pays : "
            "{country}). Utilisez l'un de ces noms : {regions}; ou laissez-le vide pour "
            "n'utiliser que les jours fériés nationaux."
        ),
        "too_many_columns": (
            "L'ajout de ces colonnes donnerait {count} colonnes; la limite est de {limit}. "
            "Rien n'a été modifié."
        ),
        "too_many_cells": (
            "L'ajout de ces colonnes donnerait {count} cellules (lignes × colonnes); la "
            "limite est de {limit}. Rien n'a été modifié."
        ),
        "national_only": (
            "Jours fériés nationaux seulement ({country}); ajoutez votre province ou votre "
            "État dans le profil d'entreprise pour inclure les jours fériés régionaux."
        ),
        "region_ignored": (
            "Aucun jour férié régional dans les données de jours fériés ({country}) : les "
            "jours fériés nationaux sont utilisés."
        ),
        "no_season": (
            "La saison n'est pas ajoutée : ce pays ({country}) ne figure pas dans la liste des "
            "pays à quatre saisons tempérées."
        ),
        "renamed": (
            "{output} est ajoutée sous le nom {name} : votre fichier a déjà une colonne "
            "appelée {output}."
        ),
        "holiday_changes": (
            "Avec holidays {version}, {count} jours signalés ont changé : {changes}."
        ),
        "holiday_changes.one": "Avec holidays {version}, 1 jour signalé a changé : {changes}.",
        "change.added": "{date} ajouté ({name})",
        "change.removed": "{date} retiré ({name})",
        "change.renamed": "{date} renommé ({name})",
        "removed": (
            "{columns} retirées : la colonne de dates dont elles étaient tirées n'existe plus "
            "ou ne contient plus de dates."
        ),
        "removed.one": (
            "{columns} retirée : la colonne de dates dont elle était tirée n'existe plus ou ne "
            "contient plus de dates."
        ),
        "derived_step": (
            "{columns} sont ajoutées par Enrichir : modifiez-les en relançant Enrichir."
        ),
        "derived_step.one": (
            "{columns} est ajoutée par Enrichir : modifiez-la en relançant Enrichir."
        ),
    },
}


def language(locale: str) -> str:
    return "fr" if locale.startswith("fr") else "en"


def text(key: str, locale: str, **fields: str) -> str:
    return _TEXT[language(locale)][key].format(**fields)


def counted(key: str, number: int, locale: str, /, **fields: str) -> str:
    """The message for a count: its ".one" form when n is 1 and there is one."""
    table = _TEXT[language(locale)]
    chosen = f"{key}.one" if number == 1 and f"{key}.one" in table else key
    return table[chosen].format(**fields)


def count(value: int, locale: str) -> str:
    return format_count(value, locale)
