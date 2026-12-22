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

from app.analytics.params import StaleColumn
from app.preparation.enrich.place import place_label
from app.presentation.format import calendar_label, format_count
from app.schemas.analysis import PresentedResult

HOLIDAY_OUTPUTS = frozenset({"is_public_holiday", "holiday_name", "is_holiday_week"})

_TEXT: Mapping[str, Mapping[str, str]] = {
    "en": {
        "per_day": "Each value is an average per day with recorded sales: the group's total "
        "divided by its days with sales ({example}: {days} days).",
        "pooled": "{keys} include days from more than one year ({years}), so each value is an "
        "average per day with recorded sales, not a total.",
        "few_holidays": "Only {flagged} of {total} days with sales were public holidays "
        "({place}): few days, and the difference does not show its cause.",
        "few_holiday_weeks": "{flagged} of {total} days with sales fell in weeks with a public "
        "holiday ({place}); this shows a difference, not its cause.",
        "no_sales_days": "{n} days in this period have no sales recorded and are not counted "
        "in the averages.",
        "no_sales_day": "{n} day in this period has no sales recorded and is not counted in "
        "the averages.",
        "no_sales_holidays": "{n} public holidays in this period have no sales recorded (for "
        "example closed days) and are not counted.",
        "no_sales_holiday": "{n} public holiday in this period has no sales recorded (for "
        "example a closed day) and is not counted.",
        "range": "{first} to {last}",
        "and": " and ",
        "stale.reason": "The holiday columns were built for {built}; your business profile now "
        "says {now}.",
        "stale.reason_missing": "The holiday columns were built for {built}, but the country "
        "in your business profile is now missing or not recognised.",
        "stale.alternative": "Refresh calendar features in Prepare data, then Enrich, and ask "
        "again.",
        "stale.alternative_missing": "Fix the country in Business profile, then refresh "
        "calendar features in Prepare data, then Enrich.",
    },
    "fr": {
        "per_day": "Chaque valeur est une moyenne par jour avec des ventes : le total du "
        "groupe divisé par ses jours avec des ventes ({example} : {days} jours).",
        "pooled": "{keys} comprennent des jours de plus d'une année ({years}) : chaque valeur "
        "est donc une moyenne par jour avec des ventes, pas un total.",
        "few_holidays": "Seuls {flagged} des {total} jours avec des ventes étaient fériés "
        "({place}) : c'est peu de jours, et l'écart n'en montre pas la cause.",
        "few_holiday_weeks": "{flagged} des {total} jours avec des ventes tombaient dans une "
        "semaine avec un jour férié ({place}); cela montre un écart, pas sa cause.",
        "no_sales_days": "{n} jours de cette période n'ont aucune vente enregistrée et ne sont "
        "pas comptés dans les moyennes.",
        "no_sales_day": "{n} jour de cette période n'a aucune vente enregistrée et n'est pas "
        "compté dans les moyennes.",
        "no_sales_holidays": "{n} jours fériés de cette période n'ont aucune vente enregistrée "
        "(par exemple des jours de fermeture) et ne sont pas comptés.",
        "no_sales_holiday": "{n} jour férié de cette période n'a aucune vente enregistrée (par "
        "exemple un jour de fermeture) et n'est pas compté.",
        "range": "{first} à {last}",
        "and": " et ",
        "stale.reason": "Les colonnes de jours fériés ont été créées pour {built}; votre profil "
        "d'entreprise indique maintenant {now}.",
        "stale.reason_missing": "Les colonnes de jours fériés ont été créées pour {built}, mais "
        "le pays de votre profil d'entreprise est maintenant absent ou non reconnu.",
        "stale.alternative": "Actualisez les jours fériés dans Préparer les données, puis "
        "Enrichir, et posez la question de nouveau.",
        "stale.alternative_missing": "Corrigez le pays dans le profil d'entreprise, puis "
        "actualisez les jours fériés dans Préparer les données, puis Enrichir.",
    },
}


def _lang(locale: str) -> str:
    return "fr" if locale.startswith("fr") else "en"


def _t(key: str, locale: str, **fields: str) -> str:
    return _TEXT[_lang(locale)][key].format(**fields)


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


def _keys(output: str, keys: Sequence[str], locale: str) -> str:
    """ "June to November" for a run of consecutive months, else "June and August"."""
    labels = [calendar_label(output, k, locale) for k in keys]
    if len(labels) > 2:
        return _t("range", locale, first=labels[0], last=labels[-1])
    return _t("and", locale).join(labels)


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
        years = [str(y) for y in grouping.get("pooled_years") or ()]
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
    return _t(
        "per_day",
        locale,
        example=calendar_label(
            output, first.get("key"), locale, place if isinstance(place, Mapping) else None
        ),
        days=format_count(first.get("days"), locale),
    )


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
            _t(
                key,
                locale,
                flagged=format_count(flagged, locale),
                total=format_count(total, locale),
                place=place or "",
            )
        )
    without = days.get("without_sales")
    if isinstance(without, int) and without > 0:
        key = "no_sales_day" if without == 1 else "no_sales_days"
        found.append(_t(key, locale, n=format_count(without, locale)))
    closed = days.get("holidays_without_sales")
    if isinstance(closed, int) and closed > 0:
        key = "no_sales_holiday" if closed == 1 else "no_sales_holidays"
        found.append(_t(key, locale, n=format_count(closed, locale)))
    return found


def stale_text(stale: StaleColumn, locale: str) -> tuple[str, str]:
    """The refusal (reason, suggested alternative) for a stale holiday column."""
    built = place_label(*stale.built_for, locale)
    if stale.now is None:
        return (
            _t("stale.reason_missing", locale, built=built),
            _t("stale.alternative_missing", locale),
        )
    now = place_label(*stale.now, locale)
    return _t("stale.reason", locale, built=built, now=now), _t("stale.alternative", locale)
