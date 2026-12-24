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
        "no_revenue_column": (
            "Confirm your revenue column (the role revenue) in Columns first: net sales, "
            "gross profit, unit prices and bands are read from it."
        ),
        "no_discount_column": (
            "Confirm your discount column (the role discount) in Columns to subtract "
            "discounts, or choose that the revenue is already net."
        ),
        "no_cost_column": (
            "Confirm your cost column (the role cost) in Columns first: gross profit is read "
            "from it."
        ),
        "no_quantity_column": (
            "Confirm your quantity column (the role quantity) in Columns first: the unit price "
            "is read from it."
        ),
        "no_net_sales": (
            "Tick net sales and choose how it is computed, or base gross profit on revenue."
        ),
        "too_few_values": (
            "{column} has too few different values for three equal groups; set your own limits."
        ),
        "choose_definition": (
            "Choose how net sales is computed: revenue minus discount, or revenue that is "
            "already net."
        ),
        "not_a_number_column": "Value bands are made from a number column.",
        "clean_first": (
            "Apply the Clean steps first, then run Enrich: {columns} would be read before "
            "Clean updates it."
        ),
        "assumption.discount": (
            "{column} is read as a line total: the discount for the whole row, not per unit."
        ),
        "assumption.cost": (
            "{column} is read as a line total: the cost for the whole row, not per unit."
        ),
        "formula.subtract_discount": "net sales = {revenue} − {discount}",
        "formula.already_net": "net sales = {revenue} (already net of discounts)",
        "formula.margin": (
            "gross profit = {base} − {cost}{basis}; gross margin (%) = gross profit ÷ {base} × "
            "100 (for a group: total gross profit ÷ total {base})"
        ),
        "formula.unit_price": (
            "unit price = {revenue} ÷ {quantity} (empty when {quantity} is 0 or the two have "
            "opposite signs)"
        ),
        "count.blank": "{n} rows have no {column}: {output} is left empty for them.",
        "count.blank.one": "1 row has no {column}: {output} is left empty for it.",
        "count.below_zero": "{n} rows have {column} below zero.",
        "count.below_zero.one": "1 row has {column} below zero.",
        "count.zero_quantity": "{n} rows have a quantity of 0: unit price is left empty.",
        "count.zero_quantity.one": "1 row has a quantity of 0: unit price is left empty.",
        "count.opposite_signs": (
            "{n} rows have quantity and revenue of opposite signs (a data error, not a "
            "return): unit price is left empty."
        ),
        "count.opposite_signs.one": (
            "1 row has quantity and revenue of opposite signs (a data error, not a return): "
            "unit price is left empty."
        ),
        "count.larger_discount": "{n} rows have a discount larger than the revenue.",
        "count.larger_discount.one": "1 row has a discount larger than the revenue.",
        "count.larger_cost": "{n} rows have a cost larger than {base}.",
        "count.larger_cost.one": "1 row has a cost larger than {base}.",
        "count.negative_net": "{n} rows have net sales below zero.",
        "count.negative_net.one": "1 row has net sales below zero.",
        "count.negative_margin": "{n} rows have a gross profit below zero.",
        "count.negative_margin.one": "1 row has a gross profit below zero.",
        "basis.revenue": " (on revenue, not net sales)",
        "fill_hint": ("If an empty {column} means zero, fill it with zero in Clean first."),
        "bands.equal": (
            "Three equal-sized groups by {column}: rows with the same value stay in one band, "
            "so the counts can differ a little."
        ),
        "bands.empty": "{n} rows have no {column}: they get no band.",
        "bands.empty.one": "1 row has no {column}: it gets no band.",
        "bands.changed": "Equal-group limits of {name} recomputed: {old} became {new}.",
        "removed_inputs": (
            "{columns} removed: a column they were read from is gone or no longer holds numbers."
        ),
        "removed_inputs.one": (
            "{columns} removed: a column it was read from is gone or no longer holds numbers."
        ),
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
        "no_revenue_column": (
            "Confirmez d'abord votre colonne de revenus (le rôle revenue) dans Colonnes : "
            "ventes nettes, bénéfice brut, prix unitaires et tranches en sont tirés."
        ),
        "no_discount_column": (
            "Confirmez votre colonne de remises (le rôle discount) dans Colonnes pour "
            "soustraire les remises, ou indiquez que les revenus sont déjà nets."
        ),
        "no_cost_column": (
            "Confirmez d'abord votre colonne de coûts (le rôle cost) dans Colonnes : le "
            "bénéfice brut en est tiré."
        ),
        "no_quantity_column": (
            "Confirmez d'abord votre colonne de quantités (le rôle quantity) dans Colonnes : "
            "le prix unitaire en est tiré."
        ),
        "no_net_sales": (
            "Cochez les ventes nettes et choisissez leur calcul, ou calculez le bénéfice brut "
            "sur les revenus."
        ),
        "too_few_values": (
            "{column} a trop peu de valeurs différentes pour trois groupes égaux; indiquez vos "
            "propres limites."
        ),
        "choose_definition": (
            "Choisissez le calcul des ventes nettes : revenus moins remises, ou revenus déjà nets."
        ),
        "not_a_number_column": "Les tranches de valeurs se font sur une colonne de nombres.",
        "clean_first": (
            "Appliquez d'abord les étapes de Nettoyer, puis lancez Enrichir : {columns} serait "
            "lue avant que Nettoyer la mette à jour."
        ),
        "assumption.discount": (
            "{column} est lue comme un total de ligne : la remise de toute la ligne, pas par unité."
        ),
        "assumption.cost": (
            "{column} est lue comme un total de ligne : le coût de toute la ligne, pas par unité."
        ),
        "formula.subtract_discount": "ventes nettes = {revenue} − {discount}",
        "formula.already_net": "ventes nettes = {revenue} (déjà nettes de remises)",
        "formula.margin": (
            "bénéfice brut = {base} − {cost}{basis}; marge brute (%) = bénéfice brut ÷ {base} × "
            "100 (pour un groupe : bénéfice brut total ÷ total de {base})"
        ),
        "formula.unit_price": (
            "prix unitaire = {revenue} ÷ {quantity} (vide quand {quantity} vaut 0 ou que les "
            "deux sont de signes opposés)"
        ),
        "count.blank": "{n} lignes sans {column} : {output} y reste vide.",
        "count.blank.one": "1 ligne sans {column} : {output} y reste vide.",
        "count.below_zero": "{n} lignes ont {column} sous zéro.",
        "count.below_zero.one": "1 ligne a {column} sous zéro.",
        "count.zero_quantity": "{n} lignes ont une quantité de 0 : le prix unitaire reste vide.",
        "count.zero_quantity.one": "1 ligne a une quantité de 0 : le prix unitaire reste vide.",
        "count.opposite_signs": (
            "{n} lignes ont une quantité et des revenus de signes opposés (une erreur de "
            "données, pas un retour) : le prix unitaire reste vide."
        ),
        "count.opposite_signs.one": (
            "1 ligne a une quantité et des revenus de signes opposés (une erreur de données, "
            "pas un retour) : le prix unitaire reste vide."
        ),
        "count.larger_discount": "{n} lignes ont une remise supérieure aux revenus.",
        "count.larger_discount.one": "1 ligne a une remise supérieure aux revenus.",
        "count.larger_cost": "{n} lignes ont un coût supérieur à {base}.",
        "count.larger_cost.one": "1 ligne a un coût supérieur à {base}.",
        "count.negative_net": "{n} lignes ont des ventes nettes sous zéro.",
        "count.negative_net.one": "1 ligne a des ventes nettes sous zéro.",
        "count.negative_margin": "{n} lignes ont un bénéfice brut sous zéro.",
        "count.negative_margin.one": "1 ligne a un bénéfice brut sous zéro.",
        "basis.revenue": " (sur les revenus et non sur les ventes nettes)",
        "fill_hint": (
            "Si {column} vide veut dire zéro, remplissez-la par zéro dans Nettoyer d'abord."
        ),
        "bands.equal": (
            "Trois groupes de même taille selon {column} : les lignes de même valeur restent "
            "dans la même tranche, les nombres peuvent donc différer un peu."
        ),
        "bands.empty": "{n} lignes sans {column} : elles n'ont pas de tranche.",
        "bands.empty.one": "1 ligne sans {column} : elle n'a pas de tranche.",
        "bands.changed": "Limites des groupes égaux de {name} recalculées : {old} devient {new}.",
        "removed_inputs": (
            "{columns} retirées : une colonne dont elles étaient tirées n'existe plus ou ne "
            "contient plus de nombres."
        ),
        "removed_inputs.one": (
            "{columns} retirée : une colonne dont elle était tirée n'existe plus ou ne "
            "contient plus de nombres."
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
