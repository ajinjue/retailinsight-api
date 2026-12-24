"""The "How this was calculated" note of each derived column a result used (PRD 10.8): what
it holds and how Enrich computed it, from its stored derivation, in English or French."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from app.analytics.contract import ToolResult, ToolWarning
from app.preparation.enrich.place import place_label
from app.schemas.datasets import DatasetColumn

# "How this was calculated": one sentence per derived column used, by output name.
_NOTES: Mapping[str, Mapping[str, str]] = {
    "en": {
        "year": "{name}: the calendar year of {source}.",
        "quarter": "{name}: the calendar quarter of {source} (Q1 is January to March).",
        "month": "{name}: the month of {source}, January to December of any year.",
        "week": "{name}: the ISO week of {source} (weeks start on Monday).",
        "day_of_week": "{name}: the day of the week of {source}, Monday to Sunday.",
        "is_weekend": "{name}: true when {source} is a Saturday or a Sunday.",
        "is_public_holiday": "{name}: true when {source} is a public holiday in {place} "
        "(holidays package {version}).",
        "holiday_name": "{name}: the public holiday's name in {place} on {source} (holidays "
        "package {version}).",
        "is_holiday_week": "{name}: true when the week (Monday to Sunday) of {source} holds a "
        "public holiday in {place}.",
        "season": "{name}: the meteorological season of {source} ({hemisphere}).",
        "north": "northern hemisphere, winter is December to February",
        "south": "southern hemisphere, winter is June to August",
        "net_sales": "{name}: {formula}, on each row.",
        "net_sales.already_net": "{name}: {revenue}, which is already net of discounts.",
        "gross_profit": "{name}: gross profit, {base} − {cost} on each row{basis} (costs read "
        "as line totals).",
        "gross_margin_pct": "{name}: gross margin (%), for each group or period the total of "
        "{margin} ÷ the total of {base} × 100{basis}, never an average of row percentages.",
        "basis.revenue": ", on revenue, not net sales",
        "unit_price_calc": "{name}: for each group or period, the total of {revenue} ÷ the "
        "total of {quantity}; rows with a quantity of 0 or with quantity and sales of opposite "
        "signs are left out.",
        "band": "{name}: Low up to and including {a}, Medium above {a} up to and including "
        "{b}, High above {b} ({how}).",
        "equal": "three equal-sized groups of {source}",
        "own": "limits set by the user",
    },
    "fr": {
        "year": "{name} : l'année civile de {source}.",
        "quarter": "{name} : le trimestre civil de {source} (T1 va de janvier à mars).",
        "month": "{name} : le mois de {source}, de janvier à décembre, toutes années confondues.",
        "week": "{name} : la semaine ISO de {source} (les semaines commencent le lundi).",
        "day_of_week": "{name} : le jour de la semaine de {source}, du lundi au dimanche.",
        "is_weekend": "{name} : vrai quand {source} tombe un samedi ou un dimanche.",
        "is_public_holiday": "{name} : vrai quand {source} est un jour férié ({place}; "
        "package holidays {version}).",
        "holiday_name": "{name} : le nom du jour férié ({place}) à la date {source} (package "
        "holidays {version}).",
        "is_holiday_week": "{name} : vrai quand la semaine (du lundi au dimanche) de {source} "
        "compte un jour férié ({place}).",
        "season": "{name} : la saison météorologique de {source} ({hemisphere}).",
        "north": "hémisphère Nord, l'hiver va de décembre à février",
        "south": "hémisphère Sud, l'hiver va de juin à août",
        "net_sales": "{name} : {formula}, sur chaque ligne.",
        "net_sales.already_net": "{name} : {revenue}, déjà nettes de remises.",
        "gross_profit": "{name} : bénéfice brut, {base} − {cost} sur chaque ligne{basis} (coûts "
        "lus comme totaux de ligne).",
        "gross_margin_pct": "{name} : marge brute (%), pour chaque groupe ou période le total de "
        "{margin} ÷ le total de {base} × 100{basis}, jamais une moyenne des pourcentages des "
        "lignes.",
        "basis.revenue": ", sur les revenus et non sur les ventes nettes",
        "unit_price_calc": "{name} : pour chaque groupe ou période, le total de {revenue} ÷ le "
        "total de {quantity}; les lignes avec une quantité de 0 ou avec une quantité et des "
        "ventes de signes opposés sont exclues.",
        "band": "{name} : Faible jusqu'à {a} inclus, Moyen au-dessus de {a} jusqu'à {b} "
        "inclus, Élevé au-dessus de {b} ({how}).",
        "equal": "trois groupes de même taille selon {source}",
        "own": "limites fixées par l'utilisateur",
    },
}


# Rows a money column added by Enrich leaves out of a result (owner decision 2026-12-23), or
# rows whose own value of a measure is empty ("empty", fix/rows-used-blank-measures): one
# app-written caveat, also under "How this was calculated". (key, singular).
_BLANK: Mapping[str, Mapping[tuple[str, bool], str]] = {
    "en": {
        ("input", False): "{n} rows have no {input} and are not included in {column}.",
        ("input", True): "{n} row has no {input} and is not included in {column}.",
        ("zero_quantity", False): (
            "{n} rows have a quantity of 0 and are not included in {column}."
        ),
        ("zero_quantity", True): "{n} row has a quantity of 0 and is not included in {column}.",
        ("opposite_signs", False): (
            "{n} rows have quantity and sales of opposite signs (a data error) and are not "
            "included in {column}."
        ),
        ("opposite_signs", True): (
            "{n} row has quantity and sales of opposite signs (a data error) and is not "
            "included in {column}."
        ),
        ("several", False): "{n} rows are not included in {column}: {parts}.",
        ("empty", False): "{n} rows have no {column} and are not included.",
        ("empty", True): "{n} row has no {column} and is not included.",
        ("part.input", False): "{n} have no {input}",
        ("part.input", True): "{n} has no {input}",
        ("part.zero_quantity", False): "{n} have a quantity of 0",
        ("part.zero_quantity", True): "{n} has a quantity of 0",
        ("part.opposite_signs", False): "{n} have quantity and sales of opposite signs",
        ("part.opposite_signs", True): "{n} has quantity and sales of opposite signs",
    },
    "fr": {
        ("input", False): "{n} lignes sans {input} ne sont pas incluses dans {column}.",
        ("input", True): "{n} ligne sans {input} n'est pas incluse dans {column}.",
        ("zero_quantity", False): (
            "{n} lignes avec une quantité de 0 ne sont pas incluses dans {column}."
        ),
        ("zero_quantity", True): (
            "{n} ligne avec une quantité de 0 n'est pas incluse dans {column}."
        ),
        ("opposite_signs", False): (
            "{n} lignes avec une quantité et des ventes de signes opposés (une erreur de "
            "données) ne sont pas incluses dans {column}."
        ),
        ("opposite_signs", True): (
            "{n} ligne avec une quantité et des ventes de signes opposés (une erreur de "
            "données) n'est pas incluse dans {column}."
        ),
        ("several", False): "{n} lignes ne sont pas incluses dans {column} : {parts}.",
        ("empty", False): "{n} lignes sans {column} ne sont pas incluses.",
        ("empty", True): "{n} ligne sans {column} n'est pas incluse.",
        ("part.input", False): "{n} sans {input}",
        ("part.input", True): "{n} sans {input}",
        ("part.zero_quantity", False): "{n} avec une quantité de 0",
        ("part.zero_quantity", True): "{n} avec une quantité de 0",
        ("part.opposite_signs", False): "{n} avec une quantité et des ventes de signes opposés",
        ("part.opposite_signs", True): "{n} avec une quantité et des ventes de signes opposés",
    },
}
_SPECIAL = frozenset({"zero_quantity", "opposite_signs"})


def _blank_kind(reason: str) -> str:
    return reason if reason in _SPECIAL else "input"


CountText = Callable[[int, str], str]  # (count, locale) -> the formatted count


def blank_caveat(warning: ToolWarning, locale: str, format_count: CountText) -> str | None:
    """The derived_blank caveat: "592 rows have no cost_amount and are not included in
    gross_profit."; with several reasons, one sentence that lists them."""
    if warning.code != "derived_blank" or not warning.count:
        return None
    table = _BLANK[_lang(locale)]
    column = warning.column or ""
    reasons = warning.reasons or {}
    if not reasons:  # the value itself is empty (any measure): never an empty list of reasons
        key = ("empty", warning.count == 1)
        return table[key].format(n=format_count(warning.count, locale), column=column)
    if len(reasons) == 1:
        reason, n = next(iter(reasons.items()))
        key = (_blank_kind(reason), n == 1)
        return table[key].format(n=format_count(n, locale), input=reason, column=column)
    parts = ", ".join(
        table[(f"part.{_blank_kind(r)}", n == 1)].format(n=format_count(n, locale), input=r)
        for r, n in reasons.items()
    )
    total = format_count(warning.count, locale)
    return table[("several", False)].format(n=total, column=column, parts=parts)


def blank_caveats(
    warnings: Sequence[ToolWarning], locale: str, format_count: CountText
) -> list[str]:
    return [c for w in warnings if (c := blank_caveat(w, locale, format_count)) is not None]


def _lang(locale: str) -> str:
    return "fr" if locale.startswith("fr") else "en"


def _used_columns(result: ToolResult) -> list[str]:
    grouping = result.grouping or {}
    names = [grouping.get("dimension")]
    names += [f.column for f in result.filters]
    if result.metric is not None:
        names.append(result.metric.column)
    return [n for n in dict.fromkeys(names) if isinstance(n, str)]


def _place(derivation: Mapping[str, Any], locale: str) -> str:
    country = derivation.get("country")
    region = derivation.get("region")
    if not isinstance(country, str):
        return ""
    return place_label(country, region if isinstance(region, str) else None, locale)


def _key(output: str, derivation: Mapping[str, Any]) -> str:
    if output == "net_sales" and derivation.get("definition") == "already_net":
        return "net_sales.already_net"
    return output


def _fields(
    name: str,
    derivation: Mapping[str, Any],
    table: Mapping[str, str],
    locale: str,
    format_count: CountText | None,
) -> dict[str, str]:
    """Every value a note may name: the column, its source and inputs, the place, the band
    limits."""
    inputs = derivation.get("inputs")
    named = {str(k): str(v) for k, v in inputs.items()} if isinstance(inputs, Mapping) else {}
    ratio = derivation.get("ratio")
    hemisphere = derivation.get("hemisphere")
    limits = derivation.get("limits")
    shown = [
        format_count(v, locale) if format_count is not None else f"{v:g}"
        for v in (limits if isinstance(limits, list) else [])
    ]
    source = str(derivation.get("source", ""))
    how = table.get(str(derivation.get("method")), "").format(source=source)
    fields = {
        "revenue": "",
        "discount": "",
        "base": "",
        "cost": "",
        "quantity": "",
        **named,
        "name": name,
        "source": source,
        "place": _place(derivation, locale),
        "version": str(derivation.get("holidays_version", "")),
        "hemisphere": table.get(str(hemisphere), "") if hemisphere else "",
        "margin": str(ratio.get("numerator", "")) if isinstance(ratio, Mapping) else "",
        "a": shown[0] if len(shown) == 2 else "",
        "b": shown[1] if len(shown) == 2 else "",
        "how": how,
        "basis": table["basis.revenue"] if derivation.get("basis") == "revenue" else "",
    }
    fields["formula"] = f"{fields['revenue']} − {fields['discount']}"
    return fields


def derived_notes(
    result: ToolResult,
    derivations: Mapping[str, Mapping[str, Any]],
    locale: str,
    format_count: CountText | None = None,
) -> list[str]:
    """One "How this was calculated" sentence per derived column the result used, then the
    rows a money column left out (the same sentence as the answer's caveat)."""
    notes = []
    table = _NOTES[_lang(locale)]
    for name in _used_columns(result):
        derivation = derivations.get(name)
        output = derivation.get("output") if derivation else None
        if not derivation or not isinstance(output, str) or output not in table:
            continue
        fields = _fields(name, derivation, table, locale, format_count)
        notes.append(table[_key(output, derivation)].format(**fields))
    if format_count is None:
        return notes
    return notes + blank_caveats(result.warnings, locale, format_count)


def derivations_of(columns: Sequence[DatasetColumn]) -> dict[str, dict[str, Any]]:
    """The derivation of each derived column, by name, for present()."""
    return {c.column_name: c.derivation for c in columns if c.is_derived and c.derivation}
