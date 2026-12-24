"""App-written sentences for answers grouped by a column Enrich derived from the date
(owner decisions 2026-12-22). They are written by the app, never left to the model, and appear
in every answer (AI or templated):

- a detail saying the values are averages per day with recorded sales, and why (groups that
  cover different numbers of days, or months that pool several years);
- for holiday columns, a caveat that only a few days were holidays and that the comparison
  shows a difference, not its cause;
- a caveat counting calendar days, and public holidays, without any sales (not counted in the
  averages);
- the refusal when a new question uses a holiday column built for another place, and the
  "How this was calculated" note of each derived column the result used.
Numbers are formatted by format_count; place names come from Babel and the holidays package,
never from the profile's text.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.analytics.calendar_groups import ORDER
from app.analytics.params import StaleColumn
from app.preparation.enrich.place import place_label
from app.presentation.format import calendar_label, format_count, format_year
from app.schemas.analysis import PresentedResult

HOLIDAY_OUTPUTS = frozenset({"is_public_holiday", "holiday_name", "is_holiday_week"})
# The roles a money column reads, as words in a sentence.
_ROLE_WORDS: Mapping[str, Mapping[str, str]] = {
    "en": {"revenue": "revenue", "discount": "discount", "cost": "cost", "quantity": "quantity"},
    "fr": {
        "revenue": "de revenus",
        "discount": "de remises",
        "cost": "de coûts",
        "quantity": "de quantités",
    },
}

_TEXT: Mapping[str, Mapping[str, str]] = {
    "en": {
        "per_day": "Each value is an average per day with recorded sales: the group's total "
        "divided by its days with sales ({example}: {days} days).",
        "per_day.one": "Each value is an average per day with recorded sales: the group's total "
        "divided by its days with sales ({example}: 1 day).",
        "pooled": "{keys} include days from more than one year ({years}), so each value is an "
        "average per day with recorded sales, not a total.",
        "few_holidays": "Only {flagged} of {total} days with sales were public holidays "
        "({place}): few days, and the difference does not show its cause.",
        "few_holidays.one": "Only 1 of {total} days with sales was a public holiday ({place}): "
        "one day, and the difference does not show its cause.",
        "few_holiday_weeks": "{flagged} of {total} days with sales fell in weeks with a public "
        "holiday ({place}); this shows a difference, not its cause.",
        "no_sales_days": "{n} days in this period have no sales recorded and are not counted "
        "in the averages.",
        "no_sales_day": "{n} day in this period has no sales recorded and is not counted in "
        "the averages.",
        "no_sales_with_holidays": "{n} days in this period have no sales recorded ({m} of them "
        "public holidays, for example closed days) and are not counted in the averages.",
        "no_sales_with_holidays.one": "{n} days in this period have no sales recorded (1 a "
        "public holiday, perhaps closed) and are not counted in the averages.",
        "no_sales_day_holiday": "{n} day in this period has no sales recorded (a public "
        "holiday, for example a closed day) and is not counted in the averages.",
        "range": "{first} to {last}",
        "and": " and ",
        "stale.reason": "The holiday columns were built for {built}; your business profile now "
        "says {now}.",
        "stale.reason_missing": "The holiday columns were built for {built}, but the country "
        "in your business profile is now missing or not recognised.",
        "stale.alternative": "Refresh calendar features in Prepare data, then Enrich, and ask "
        "again.",
        "stale.reason_region": "The holiday columns were built for {built}, but the province or "
        "state in your business profile is not recognised for {country}.",
        "stale.alternative_region": "Fix the province or state in Business profile (or leave it "
        "empty for national holidays), then refresh calendar features in Prepare data, then "
        "Enrich.",
        "stale.source_reason": "{column} was read from {source} as the {role} column, and the "
        "column roles have changed since.",
        "stale.source_alternative": "Run Enrich again in Prepare data to rebuild it from the "
        "current roles, then ask again.",
        "stale.input_reason": "{column} was read from {source}, which must be rebuilt first: "
        "the column roles have changed since.",
        "stale.alternative_missing": "Fix the country in Business profile, then refresh "
        "calendar features in Prepare data, then Enrich.",
    },
    "fr": {
        "per_day": "Chaque valeur est une moyenne par jour avec des ventes : le total du "
        "groupe divisé par ses jours avec des ventes ({example} : {days} jours).",
        "per_day.one": "Chaque valeur est une moyenne par jour avec des ventes : le total du "
        "groupe divisé par ses jours avec des ventes ({example} : 1 jour).",
        "pooled": "{keys} comprennent des jours de plus d'une année ({years}) : chaque valeur "
        "est donc une moyenne par jour avec des ventes, pas un total.",
        "few_holidays": "Seuls {flagged} des {total} jours avec des ventes étaient fériés "
        "({place}) : c'est peu de jours, et l'écart n'en montre pas la cause.",
        "few_holidays.one": "Seul 1 des {total} jours avec des ventes était férié ({place}) : "
        "c'est un seul jour, et l'écart n'en montre pas la cause.",
        "few_holiday_weeks": "{flagged} des {total} jours avec des ventes tombaient dans une "
        "semaine avec un jour férié ({place}); cela montre un écart, pas sa cause.",
        "few_holiday_weeks.one": "1 des {total} jours avec des ventes tombait dans une semaine "
        "avec un jour férié ({place}); cela montre un écart, pas sa cause.",
        "no_sales_days": "{n} jours de cette période n'ont aucune vente enregistrée et ne sont "
        "pas comptés dans les moyennes.",
        "no_sales_day": "{n} jour de cette période n'a aucune vente enregistrée et n'est pas "
        "compté dans les moyennes.",
        "no_sales_with_holidays": "{n} jours de cette période n'ont aucune vente (dont {m} "
        "jours fériés, peut-être fermés) et ne sont pas comptés dans les moyennes.",
        "no_sales_with_holidays.one": "{n} jours de cette période n'ont aucune vente (dont 1 "
        "jour férié, peut-être fermé) et ne sont pas comptés dans les moyennes.",
        "no_sales_day_holiday": "{n} jour de cette période n'a aucune vente enregistrée (un "
        "jour férié, par exemple un jour de fermeture) et n'est pas compté dans les moyennes.",
        "range": "{first} à {last}",
        "and": " et ",
        "stale.reason": "Les colonnes de jours fériés ont été créées pour ce lieu : {built}; "
        "votre profil d'entreprise indique maintenant : {now}.",
        "stale.reason_missing": "Les colonnes de jours fériés ont été créées pour ce lieu : "
        "{built}; le pays de votre profil d'entreprise est maintenant absent ou non reconnu.",
        "stale.alternative": "Actualisez les jours fériés dans Préparer les données, puis "
        "Enrichir, et posez la question de nouveau.",
        "stale.reason_region": "Les colonnes de jours fériés ont été créées pour ce lieu : "
        "{built}; la province ou l'État de votre profil d'entreprise n'est pas reconnu (pays : "
        "{country}).",
        "stale.alternative_region": "Corrigez la province ou l'État dans le profil d'entreprise "
        "(ou laissez-le vide pour les jours fériés nationaux), puis actualisez les jours fériés "
        "dans Préparer les données, puis Enrichir.",
        "stale.source_reason": "{column} a été tirée de {source} comme colonne {role}, et les "
        "rôles des colonnes ont changé depuis.",
        "stale.source_alternative": "Relancez Enrichir dans Préparer les données pour la "
        "recréer selon les rôles actuels, puis posez la question de nouveau.",
        "stale.input_reason": "{column} a été tirée de {source}, qu'il faut d'abord recréer : "
        "les rôles des colonnes ont changé depuis.",
        "stale.alternative_missing": "Corrigez le pays dans le profil d'entreprise, puis "
        "actualisez les jours fériés dans Préparer les données, puis Enrichir.",
    },
}


def _lang(locale: str) -> str:
    return "fr" if locale.startswith("fr") else "en"


def _t(key: str, locale: str, **fields: str) -> str:
    return _TEXT[_lang(locale)][key].format(**fields)


def _counted(key: str, number: object, locale: str, /, **fields: str) -> str:
    """The sentence for a count: its ".one" form when n is 1 and there is one."""
    table = _TEXT[_lang(locale)]
    chosen = f"{key}.one" if number == 1 and f"{key}.one" in table else key
    return table[chosen].format(**fields)


def _grouping(result: PresentedResult) -> Mapping[str, Any]:
    return result.grouping or {}


def _calendar_days(result: PresentedResult) -> Mapping[str, Any]:
    data = result.data if isinstance(result.data, Mapping) else {}
    days = data.get("calendar_days")
    return days if isinstance(days, Mapping) else {}


def _place(grouping: Mapping[str, Any], locale: str) -> str | None:
    place = grouping.get("holiday_place")
    if not isinstance(place, Mapping) or not isinstance(place.get("country"), str):
        return None
    region = place.get("region")
    return place_label(place["country"], region if isinstance(region, str) else None, locale)


def _runs(output: str, keys: Sequence[str]) -> list[list[str]]:
    """The keys as runs of consecutive values in their cyclic calendar order (November,
    December, January is one run)."""
    order = list(ORDER.get(output, ()))
    chosen = [k for k in order if k in keys]
    if not chosen:
        return [list(keys)]
    runs: list[list[str]] = []
    for key in chosen:
        if runs and order.index(key) == order.index(runs[-1][-1]) + 1:
            runs[-1].append(key)
        else:
            runs.append([key])
    if len(runs) > 1 and runs[0][0] == order[0] and runs[-1][-1] == order[-1]:
        runs[0] = runs.pop() + runs[0]  # the run wraps around the end of the year
    return runs


def _keys(output: str, keys: Sequence[str], locale: str) -> str:
    """ "June to November" for a run of three or more consecutive values, the values themselves
    otherwise; runs joined by commas and "and"."""
    parts = []
    for run in _runs(output, keys):
        labels = [calendar_label(output, k, locale) for k in run]
        if len(labels) > 2:
            parts.append(_t("range", locale, first=labels[0], last=labels[-1]))
        else:
            parts.extend(labels)
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + _t("and", locale) + parts[-1]


def _sentence(text: str) -> str:
    """A sentence starts with a capital, even when it starts with a French month ("juin")."""
    return text[:1].upper() + text[1:]


def per_day_detail(result: PresentedResult) -> str | None:
    """The detail saying the values are averages per day with recorded sales (None when the
    result is not per day by a calendar column)."""
    grouping = _grouping(result)
    output = grouping.get("calendar")
    if not isinstance(output, str) or grouping.get("normalise") != "per_day":
        return None
    locale = result.display.locale
    if grouping.get("normalise_reason") == "pooled_years":
        keys = [k for k in grouping.get("pooled_keys") or () if isinstance(k, str)]
        years = [format_year(y) for y in grouping.get("pooled_years") or () if isinstance(y, int)]
        if keys and years:
            return _sentence(
                _t(
                    "pooled",
                    locale,
                    keys=_keys(output, keys, locale),
                    years=_t("and", locale).join([", ".join(years[:-1]), years[-1]])
                    if len(years) > 1
                    else years[0],
                )
            )
    data = result.data if isinstance(result.data, Mapping) else {}
    rows = [r for r in data.get("rows") or () if isinstance(r, Mapping) and "days" in r]
    if not rows:
        return None
    first = next((r for r in rows if r.get("rank") == 1), rows[0])
    place = grouping.get("holiday_place")
    return _counted(
        "per_day",
        first.get("days"),
        locale,
        example=calendar_label(
            output, first.get("key"), locale, place if isinstance(place, Mapping) else None
        ),
        days=format_count(first.get("days"), locale),
    )


def holiday_count(result: PresentedResult) -> str:
    """The number of holiday days the app's few-holidays caveat names, formatted ("" when the
    result has no such caveat)."""
    grouping = _grouping(result)
    flagged = _calendar_days(result).get("flagged_days")
    if grouping.get("calendar") not in HOLIDAY_OUTPUTS or not isinstance(flagged, int):
        return ""
    return format_count(flagged, result.display.locale)


def calendar_caveats(result: PresentedResult) -> list[str]:
    """The holiday caveat and the days-without-sales caveats, in that order."""
    grouping = _grouping(result)
    output = grouping.get("calendar")
    days = _calendar_days(result)
    if not isinstance(output, str) or not days:
        return []
    locale = result.display.locale
    found = []
    place = _place(grouping, locale)
    flagged, total = days.get("flagged_days"), days.get("with_sales")
    if output in HOLIDAY_OUTPUTS and isinstance(flagged, int) and isinstance(total, int):
        key = "few_holiday_weeks" if output == "is_holiday_week" else "few_holidays"
        found.append(
            _counted(
                key,
                flagged,
                locale,
                flagged=format_count(flagged, locale),
                total=format_count(total, locale),
                place=place or "",
            )
        )
    without = days.get("without_sales")
    closed = days.get("holidays_without_sales")
    if isinstance(without, int) and without > 0:
        # One sentence: the holidays without sales are among the days without sales.
        closed = closed if isinstance(closed, int) else 0
        if without == 1:
            key = "no_sales_day_holiday" if closed else "no_sales_day"
        else:
            key = "no_sales_with_holidays" if closed else "no_sales_days"
        found.append(
            _counted(
                key, closed, locale, n=format_count(without, locale), m=format_count(closed, locale)
            )
        )
    return found


def stale_text(stale: StaleColumn, locale: str) -> tuple[str, str]:
    """The refusal (reason, suggested alternative) for a stale holiday column, or a money or
    band column whose input changed role."""
    if stale.kind == "source" and stale.role is None:  # read from a stale column
        return (
            _t("stale.input_reason", locale, column=stale.column, source=stale.source or ""),
            _t("stale.source_alternative", locale),
        )
    if stale.kind == "source":
        role = _ROLE_WORDS[_lang(locale)].get(stale.role or "", stale.role or "")
        return (
            _t(
                "stale.source_reason",
                locale,
                column=stale.column,
                source=stale.source or "",
                role=role,
            ),
            _t("stale.source_alternative", locale),
        )
    built = place_label(*stale.built_for, locale)
    if stale.region_unknown_in is not None:
        country = place_label(stale.region_unknown_in, None, locale)
        return (
            _t("stale.reason_region", locale, built=built, country=country),
            _t("stale.alternative_region", locale),
        )
    if stale.now is None:
        return (
            _t("stale.reason_missing", locale, built=built),
            _t("stale.alternative_missing", locale),
        )
    now = place_label(*stale.now, locale)
    return _t("stale.reason", locale, built=built, now=now), _t("stale.alternative", locale)
