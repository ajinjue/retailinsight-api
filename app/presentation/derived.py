"""The "How this was calculated" note of each derived column a result used (PRD 10.8): what
it holds and how Enrich computed it, from its stored derivation, in English or French."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.analytics.contract import ToolResult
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
    },
}


def _lang(locale: str) -> str:
    return "fr" if locale.startswith("fr") else "en"


def _used_columns(result: ToolResult) -> list[str]:
    grouping = result.grouping or {}
    names = [grouping.get("dimension")]
    names += [f.column for f in result.filters]
    if result.metric is not None:
        names.append(result.metric.column)
    return [n for n in dict.fromkeys(names) if isinstance(n, str)]


def derived_notes(
    result: ToolResult, derivations: Mapping[str, Mapping[str, Any]], locale: str
) -> list[str]:
    """One "How this was calculated" sentence per derived column the result used."""
    notes = []
    table = _NOTES[_lang(locale)]
    for name in _used_columns(result):
        derivation = derivations.get(name)
        output = derivation.get("output") if derivation else None
        if not derivation or not isinstance(output, str) or output not in table:
            continue
        country = derivation.get("country")
        region = derivation.get("region")
        place = (
            place_label(country, region if isinstance(region, str) else None, locale)
            if isinstance(country, str)
            else ""
        )
        hemisphere = derivation.get("hemisphere")
        notes.append(
            table[output].format(
                name=name,
                source=str(derivation.get("source", "")),
                place=place,
                version=str(derivation.get("holidays_version", "")),
                hemisphere=table.get(str(hemisphere), "") if hemisphere else "",
            )
        )
    return notes


def derivations_of(columns: Sequence[DatasetColumn]) -> dict[str, dict[str, Any]]:
    """The derivation of each derived column, by name, for present()."""
    return {c.column_name: c.derivation for c in columns if c.is_derived and c.derivation}
