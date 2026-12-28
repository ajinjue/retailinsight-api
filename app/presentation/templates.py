"""The templated answer (FR-38): used when the AI explanation fails its checks twice.

Same structure as an AI answer (headline, details, caveats) and the same limits, for every
tool, in English or French by the business locale. Every number is a display string from the
result (app/presentation/format.py), so a templated answer always passes grounding; tests run
each tool in all four locales through the limits and the grounding check.

Labels from the data (category names, column names) are used whole or not at all: a label
too long for the word limits is replaced by a generic phrase, never cut, so a name such as
"USB-C Cable 2m" is never shortened into a stray number.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

from app.analytics.blank import readable_lower
from app.analytics.periods import unit_end, unit_start
from app.presentation.answer import (
    CAVEAT_WORDS,
    DETAIL_WORDS,
    HEADLINE_WORDS,
    MAX_CAVEATS,
    MAX_DETAILS,
    StructuredAnswer,
    count_words,
)
from app.presentation.calendar_notes import calendar_caveats, holiday_count, per_day_detail
from app.presentation.derived import blank_caveats
from app.presentation.format import (
    DASH,
    format_count,
    format_date,
    format_period,
    format_period_label,
    hidden_values,
)
from app.presentation.sanitize import INPUT_FACTOR, sanitize_text
from app.presentation.undated import (
    blank_label,
    rows_used_text,
    undated_caveat,
    undated_warning,
)
from app.schemas.analysis import PresentedResult

LABEL_WORDS = 5
LABEL_CHARS = 60

_TEXT: Mapping[str, Mapping[str, str]] = {
    "en": {
        "agg.sum": "Total {column}",
        "agg.mean": "Average {column}",
        "agg.median": "Median {column}",
        "agg.count": "Count of {column}",
        "agg.count_distinct": "Number of different {column} values",
        "agg.min": "Lowest {column}",
        "agg.max": "Highest {column}",
        "agg.ratio": "{column} (totals divided)",
        "metric": "the metric",
        "column": "the column",
        "group": "the first group",
        "period": "Period: {period}.",
        "rows_used": "Based on {rows} rows.",
        "rows_used_focus": "Based on {rows} rows for this period and {base} for the comparison "
        "period.",
        "empty": "No rows matched the filters and period, so there is nothing to show.",
        "aggregate.headline": "{metric}: {value}.",
        "group.headline": "{metric} by {dimension}: {key} comes first with {value}.",
        "group.headline.per_day": "{metric} per day by {dimension}: {key} comes first with "
        "{value} a day.",
        "group.detail": "{groups} groups compared.",
        "top.headline": "{metric} by {dimension}: {key} ranks first with {value}.",
        "top.headline.per_day": "{metric} per day by {dimension}: {key} ranks first with "
        "{value} a day.",
        "top.detail": "{shown} of {groups} groups shown.",
        "top.single.top": "{metric} by {dimension} is highest for {key}: {value}.",
        "top.single.bottom": "{metric} by {dimension} is lowest for {key}: {value}.",
        "top.single.top.per_day": "{metric} per day by {dimension} is highest for {key}: "
        "{value} a day.",
        "top.single.bottom.per_day": "{metric} per day by {dimension} is lowest for {key}: "
        "{value} a day.",
        "series.headline": "{metric} by {grain}: average {mean}, from {min} to {max}.",
        "series.detail": "Highest in the period starting {max_period}; lowest in the period "
        "starting {min_period}.",
        "compare.headline": "{metric} was {value_a} in {period}, a change of {change}{pct} from "
        "{base}.",
        "compare.headline.short": "{metric} was {value_a}, a change of {change}{pct} from "
        "{value_b}.",
        "compare.pct": " ({pct_change})",
        "compare.detail": "Base period {base}: {value_b}.",
        "compare.periods": "Period of interest: {period}; base period: {base}.",
        "correlation.headline": "Correlation between {x} and {y}: {coefficient}.",
        "correlation.detail": "Method: {method}, over {n} rows with both values.",
        "outlier.headline": "{flagged} unusual values found for {metric}.",
        "outlier.detail": "Usual range: {lower} to {upper}.",
        "outlier.detail_upper": "Usual range: up to {upper}.",
        "focus.yes_one": "Yes, in {period}, {date} was unusually {direction}: {value}.",
        "focus.yes_many": "Yes, {count} values in {period} were unusual.",
        "focus.no": "No, {period} was not unusual.",
        "focus.no_rows": "No sales were recorded for {period}.",
        "focus.no_rows_day": "No sales were recorded for {period}.",
        "focus.no_values": "{metric} is not available for {period}: its rows have no {column}.",
        "focus.no_values_day": "{metric} is not available for {period}: its rows have no {column}.",
        "focus.short": "There is not enough earlier data to judge {period}: only {count} "
        "{earlier}.",
        "focus.short_day": "There is not enough earlier data to judge {period}: only {count} "
        "{earlier}.",
        "focus.no_day": "No, {period} was not unusual.",
        "focus.yes_one_day": "Yes, {period} was unusually {direction}: {value}.",
        "focus.baseline": "Compared with {baseline}.",
        "focus.value": "{period}: {value}.",
        "focus.value_baseline": "{period}: {value}. Compared with {baseline}.",
        "focus.others": "Also unusual earlier: {dates}.",
        "focus.checked": "{checked} of {asked} {units} had sales.",
        "focus.checked_data": "{checked} of {asked} {units} had data.",
        "focus.no_data": "No data was recorded for {period}.",
        "focus.no_data_day": "No data was recorded for {period}.",
        "focus.partial": "No verdict for {period}: it covers only part of a {unit}.",
        "unit.week": "week",
        "unit.month": "month",
        "unit.quarter": "quarter",
        "direction.high": "high",
        "direction.low": "low",
        "earlier.day": "earlier days",
        "earlier.week": "earlier weeks",
        "earlier.month": "earlier months",
        "earlier.quarter": "earlier quarters",
        "units.day": "days",
        "units.week": "weeks",
        "units.month": "months",
        "units.quarter": "quarters",
        "missing.headline": "{columns} columns have missing values.",
        "missing.detail": "{rows} rows checked.",
        "missing.derived": "{n} columns added by Enrich are left out: they are empty by "
        "design on rows without a date or on days without a holiday.",
        "missing.derived.one": "1 column added by Enrich is left out: it is empty by design on "
        "rows without a date or on days without a holiday.",
        "duplicate.headline": "{duplicates} duplicate rows ({percent}).",
        "duplicate.detail": "{rows} rows checked.",
        "overview.headline": "The dataset has {rows} rows and {columns} columns.",
        "overview.headline.derived": "The dataset has {rows} rows and {columns} columns "
        "({derived} of them added by Enrich).",
        "overview.detail": "{missing} missing cells and {duplicates} duplicate rows.",
        "overview.dates": "Dates from {start} to {end}.",
        "grain.day": "day",
        "grain.week": "week",
        "grain.month": "month",
        "grain.quarter": "quarter",
        "warning.partial_period": "Part of the period has no data or is not finished yet.",
        "warning.empty_period": "No data falls in the requested period.",
        "warning.unknown_time_zone": "The business time zone was not recognised; dates use "
        "the default zone.",
        "warning.zero_base": "A base of zero has no percentage change.",
        "warning.not_causation": "A correlation does not show that one causes the other.",
        "warning.constant_values": "A column with a single value has no correlation.",
        "warning.too_few_values": "There are too few values to flag unusual ones reliably.",
        "warning.truncated": "Only part of a long list is shown.",
        "warning.missing_values": "Some rows have no value in a column used here.",
    },
    "fr": {
        "agg.sum": "Total de {column}",
        "agg.mean": "Moyenne de {column}",
        "agg.median": "Médiane de {column}",
        "agg.count": "Nombre de valeurs de {column}",
        "agg.count_distinct": "Nombre de valeurs différentes de {column}",
        "agg.min": "Minimum de {column}",
        "agg.max": "Maximum de {column}",
        "agg.ratio": "{column} (totaux divisés)",
        "metric": "la mesure",
        "column": "la colonne",
        "group": "le premier groupe",
        "period": "Période : {period}.",
        "rows_used": "Calculé sur {rows} lignes.",
        "rows_used_focus": "Calculé sur {rows} lignes pour cette période et {base} pour la "
        "période de comparaison.",
        "empty": "Aucune ligne ne correspond aux filtres et à la période.",
        "aggregate.headline": "{metric} : {value}.",
        "group.headline": "{metric} par {dimension} : {key} arrive en tête avec {value}.",
        "group.headline.per_day": "{metric} par jour, par {dimension} : {key} arrive en tête "
        "avec {value} par jour.",
        "group.detail": "{groups} groupes comparés.",
        "top.headline": "{metric} par {dimension} : {key} est premier avec {value}.",
        "top.headline.per_day": "{metric} par jour, par {dimension} : {key} est premier avec "
        "{value} par jour.",
        "top.detail": "{shown} groupes affichés sur {groups}.",
        "top.single.top": "{metric} par {dimension} : la valeur la plus élevée est celle de "
        "{key}, avec {value}.",
        "top.single.bottom": "{metric} par {dimension} : la valeur la plus faible est celle de "
        "{key}, avec {value}.",
        "top.single.top.per_day": "{metric} par jour, par {dimension} : la valeur la plus "
        "élevée est celle de {key}, avec {value} par jour.",
        "top.single.bottom.per_day": "{metric} par jour, par {dimension} : la valeur la plus "
        "faible est celle de {key}, avec {value} par jour.",
        "series.headline": "{metric} par {grain} : moyenne {mean}, de {min} à {max}.",
        "series.detail": "Le plus haut dans la période commençant le {max_period}; le plus bas "
        "dans celle commençant le {min_period}.",
        "compare.headline": "{metric} : {value_a} pour la période {period}, soit une variation "
        "de {change}{pct} par rapport à la période {base}.",
        "compare.headline.short": "{metric} : {value_a}, soit une variation de {change}{pct} "
        "par rapport à {value_b}.",
        "compare.pct": " ({pct_change})",
        "compare.detail": "Période de référence {base} : {value_b}.",
        "compare.periods": "Période étudiée : {period}; période de référence : {base}.",
        "correlation.headline": "Corrélation entre {x} et {y} : {coefficient}.",
        "correlation.detail": "Méthode : {method}, sur {n} lignes ayant les deux valeurs.",
        "outlier.headline": "{flagged} valeurs inhabituelles trouvées pour {metric}.",
        "outlier.detail": "Plage habituelle : de {lower} à {upper}.",
        "outlier.detail_upper": "Plage habituelle : jusqu'à {upper}.",
        "focus.yes_one": "Oui, pour la période {period}, les ventes du {date} sont "
        "inhabituellement {direction} : {value}.",
        "focus.yes_one_day": "Oui, les ventes du {period} sont inhabituellement {direction} : "
        "{value}.",
        "focus.yes_many": "Oui, {count} valeurs inhabituelles pour la période {period}.",
        "focus.no": "Non, rien d'inhabituel pour la période {period}.",
        "focus.no_day": "Non, rien d'inhabituel le {period}.",
        "focus.no_rows": "Aucune vente n'a été enregistrée pour la période {period}.",
        "focus.no_rows_day": "Aucune vente n'a été enregistrée le {period}.",
        "focus.no_values": "{metric} n'est pas disponible pour la période {period} : ses lignes "
        "n'ont pas de {column}.",
        "focus.no_values_day": "{metric} n'est pas disponible le {period} : ses lignes n'ont pas "
        "de {column}.",
        "focus.short": "Il n'y a pas assez de données antérieures pour juger la période {period} : "
        "seulement {count} {earlier}.",
        "focus.short_day": "Il n'y a pas assez de données antérieures pour juger le {period} : "
        "seulement {count} {earlier}.",
        "focus.baseline": "Comparé à la période {baseline}.",
        "focus.value": "{period} : {value}.",
        "focus.value_baseline": "{period} : {value}. Comparé à la période {baseline}.",
        "focus.others": "Aussi inhabituel auparavant : {dates}.",
        "focus.checked": "{checked} {units} sur {asked} ont des ventes.",
        "focus.checked_data": "{checked} {units} sur {asked} ont des données.",
        "focus.no_data": "Aucune donnée n'a été enregistrée pour la période {period}.",
        "focus.no_data_day": "Aucune donnée n'a été enregistrée le {period}.",
        "focus.partial": "Pas de verdict pour la période {period} : elle ne couvre qu'une partie "
        "{unit}.",
        "unit.week": "d'une semaine",
        "unit.month": "d'un mois",
        "unit.quarter": "d'un trimestre",
        "direction.high": "élevées",
        "direction.low": "basses",
        "earlier.day": "jours antérieurs",
        "earlier.week": "semaines antérieures",
        "earlier.month": "mois antérieurs",
        "earlier.quarter": "trimestres antérieurs",
        "units.day": "jours",
        "units.week": "semaines",
        "units.month": "mois",
        "units.quarter": "trimestres",
        "missing.headline": "{columns} colonnes ont des valeurs manquantes.",
        "missing.detail": "{rows} lignes vérifiées.",
        "missing.derived": "{n} colonnes ajoutées par Enrichir sont exclues : elles sont vides "
        "par conception sur les lignes sans date ou les jours sans jour férié.",
        "missing.derived.one": "1 colonne ajoutée par Enrichir est exclue : elle est vide par "
        "conception sur les lignes sans date ou les jours sans jour férié.",
        "duplicate.headline": "{duplicates} lignes en double ({percent}).",
        "duplicate.detail": "{rows} lignes vérifiées.",
        "overview.headline": "Le jeu de données compte {rows} lignes et {columns} colonnes.",
        "overview.headline.derived": "Le jeu de données compte {rows} lignes et {columns} "
        "colonnes (dont {derived} ajoutées par Enrichir).",
        "overview.headline.derived.one": "Le jeu de données compte {rows} lignes et {columns} "
        "colonnes (dont 1 ajoutée par Enrichir).",
        "overview.detail": "{missing} cellules vides et {duplicates} lignes en double.",
        "overview.dates": "Dates du {start} au {end}.",
        "grain.day": "jour",
        "grain.week": "semaine",
        "grain.month": "mois",
        "grain.quarter": "trimestre",
        "warning.partial_period": "Une partie de la période n'a pas de données ou n'est pas "
        "terminée.",
        "warning.empty_period": "Aucune donnée dans la période demandée.",
        "warning.unknown_time_zone": "Le fuseau horaire de l'entreprise est inconnu; les dates "
        "utilisent le fuseau par défaut.",
        "warning.zero_base": "Une base nulle n'a pas de variation en pourcentage.",
        "warning.not_causation": "Une corrélation ne montre pas qu'une valeur cause l'autre.",
        "warning.constant_values": "Une colonne à valeur unique n'a pas de corrélation.",
        "warning.too_few_values": "Trop peu de valeurs pour repérer des valeurs inhabituelles.",
        "warning.truncated": "Seule une partie d'une longue liste est affichée.",
        "warning.missing_values": "Certaines lignes n'ont pas de valeur dans une colonne utilisée.",
    },
}


class _Writer:
    def __init__(self, result: PresentedResult) -> None:
        self.result = result
        self.locale = result.display.locale
        self.lang = "fr" if self.locale.startswith("fr") else "en"
        self.values = result.display.values
        self.grouping = result.grouping or {}

    def t(self, name: str, **fields: str) -> str:
        return _TEXT[self.lang][name].format(**fields)

    def v(self, key: str) -> str:
        return self.values.get(key, DASH)

    def label(self, text: Any, fallback: str) -> str:
        """A label from the data, whole, or the fallback phrase if it is too long.

        Data labels are cleaned like AI text (bidi overrides, zero-width characters, markup)
        before they are measured, so a category name cannot reorder the sentence around it.
        """
        value = sanitize_text(str(text), max_chars=LABEL_CHARS * INPUT_FACTOR) if text else ""
        if not value or len(value) > LABEL_CHARS or count_words(value) > LABEL_WORDS:
            return self.t(fallback)
        return value

    def metric(self) -> str:
        metric = self.result.metric
        if metric is None:
            return self.t("metric")
        column = self.label(metric.column, "column")
        return self.t(f"agg.{metric.agg}", column=column)

    def count(self, value: int) -> str:
        return format_count(value, self.locale)

    def first_row(self, column: str) -> str | None:
        """The column's cell in the first-ranked row: the row ranked 1 when the table has a
        rank (groups in calendar order), else the first row."""
        table = self.result.display.table
        if table is None or not table.rows or column not in table.columns:
            return None
        row = table.rows[0]
        if "rank" in table.columns:
            at = table.columns.index("rank")
            row = next((r for r in table.rows if r[at] == "1"), row)
        return row[table.columns.index(column)]

    def rows_shown(self) -> int:
        table = self.result.display.table
        return len(table.rows) if table is not None else 0


def _aggregate(w: _Writer) -> tuple[str, list[str]]:
    return w.t("aggregate.headline", metric=w.metric(), value=w.v("value")), []


def _grouped(w: _Writer, kind: str) -> tuple[str, list[str]]:
    key = w.label(w.first_row("key"), "group")
    value = w.first_row("value") or DASH
    dimension = w.label(w.grouping.get("dimension"), "column")
    name = f"{kind}.headline"
    if kind == "top" and w.rows_shown() == 1:
        # One group answers the question: say whether it is the highest or the lowest, never
        # "ranks first" or "top 1" (owner, 2026-12-28).
        name = f"top.single.{'bottom' if w.grouping.get('direction') == 'bottom' else 'top'}"
    if w.grouping.get("normalise") == "per_day":
        name += ".per_day"
    headline = w.t(name, metric=w.metric(), dimension=dimension, key=key, value=value)
    if kind == "top" and w.rows_shown() == 1:
        return headline, []  # the period and row count follow; "1 of N groups" adds nothing
    if kind == "top":
        detail = w.t("top.detail", shown=w.count(w.rows_shown()), groups=w.v("groups"))
    else:
        detail = w.t("group.detail", groups=w.v("groups"))
    return headline, [detail]


def _series(w: _Writer) -> tuple[str, list[str]]:
    grain = w.t(f"grain.{w.grouping.get('grain', 'month')}")
    headline = w.t(
        "series.headline",
        metric=w.metric(),
        grain=grain,
        mean=w.v("summary.mean"),
        min=w.v("summary.min"),
        max=w.v("summary.max"),
    )
    detail = w.t(
        "series.detail", max_period=w.v("summary.max_period"), min_period=w.v("summary.min_period")
    )
    return headline, [detail]


def _compare(w: _Writer) -> tuple[str, list[str]]:
    """The current amount first, then the change (owner decision 2026-12-28): never "were
    -$4,232.86" or "down -$3,459.90". A zero base has no percentage."""
    period, base = _compare_periods(w)
    pct = w.v("pct_change")
    fields = {
        "metric": w.metric(),
        "value_a": w.v("period_a.value"),
        "value_b": w.v("period_b.value"),
        "change": w.v("change"),
        "pct": w.t("compare.pct", pct_change=pct) if pct != DASH else "",
    }
    headline = w.t("compare.headline", period=period or DASH, base=base or DASH, **fields)
    if period and base and _within(headline, HEADLINE_WORDS):
        return headline, [w.t("compare.detail", base=base, value_b=fields["value_b"])]
    headline = w.t("compare.headline.short", **fields)
    details = []
    if period and base:
        details.append(w.t("compare.periods", period=period, base=base))
    return headline, details


def _compare_periods(w: _Writer) -> tuple[str | None, str | None]:
    """The two periods as shown: the KPI's, or the date range and period_b's dates."""
    kpi = w.result.display.kpi
    if kpi is not None and kpi.period and kpi.base_period:
        return kpi.period, kpi.base_period
    period_b = w.grouping.get("period_b")
    base = None
    if isinstance(period_b, Mapping) and period_b.get("start") and period_b.get("end"):
        base = format_period(period_b["start"], period_b["end"], w.locale)
    return w.result.display.date_range, base


def _correlation(w: _Writer) -> tuple[str, list[str]]:
    x = w.label(w.grouping.get("x"), "column")
    y = w.label(w.grouping.get("y"), "column")
    headline = w.t("correlation.headline", x=x, y=y, coefficient=w.v("coefficient"))
    detail = w.t("correlation.detail", method=w.v("method"), n=w.v("n"))
    return headline, [detail]


def _outlier(w: _Writer) -> tuple[str, list[str]]:
    data = w.result.data if isinstance(w.result.data, Mapping) else {}
    if isinstance(data.get("focus"), Mapping):
        return _focus(w, data)
    flagged = w.count(len(data.get("flagged") or []))
    headline = w.t("outlier.headline", flagged=flagged, metric=w.metric())
    details = []
    if "bounds.lower" in hidden_values(w.result.tool_name, data):
        details.append(w.t("outlier.detail_upper", upper=w.v("bounds.upper")))
    elif w.v("bounds.lower") != DASH:
        details.append(w.t("outlier.detail", lower=w.v("bounds.lower"), upper=w.v("bounds.upper")))
    return headline, details


def _no_verdict(w: _Writer, reason: str, period: str, day: str, grain: str) -> str | None:
    """The headline of a focus without a verdict, by its reason (None when there is one)."""
    if reason == "no_rows":
        sales = w.result.unit == "currency"
        return w.t(f"focus.{'no_rows' if sales else 'no_data'}{day}", period=period)
    if reason == "no_values":  # rows, but none has a value: not available
        column = w.label(w.result.metric.column if w.result.metric else "", "column")
        return w.t(f"focus.no_values{day}", metric=w.metric(), period=period, column=column)
    if reason == "partial_period":
        return w.t("focus.partial", period=period, unit=w.t(f"unit.{grain}"))
    if reason == "too_little_history":
        count = w.v("baseline.n")
        earlier = w.t(f"earlier.{grain}")
        return w.t(f"focus.short{day}", period=period, count=count, earlier=earlier)
    return None


def _focus(w: _Writer, data: Mapping[str, Any]) -> tuple[str, list[str]]:
    """outlier_check on one short asked period: the verdict for it, then its history."""
    focus, baseline = data["focus"], data.get("baseline") or {}
    grain = str(w.grouping.get("grain", "day"))
    period = w.result.display.date_range or DASH
    day = "_day" if focus.get("start") == focus.get("end") else ""
    flagged = [r for r in data.get("flagged") or [] if isinstance(r, Mapping)]
    cells = _flagged_cells(w, flagged)
    asked = [cells[i] for i, r in enumerate(flagged) if r.get("asked")]
    sales = w.result.unit == "currency"  # a money metric: "sales"; otherwise "data"
    no_verdict = _no_verdict(w, str(focus.get("reason")), period, day, grain)
    if no_verdict is not None:
        headline = no_verdict
    elif not focus.get("unusual"):
        headline = w.t(f"focus.no{day}", period=period)
    elif len(asked) == 1:
        direction = w.t(f"direction.{asked[0][1]}")
        headline = w.t(
            f"focus.yes_one{day}",
            period=period,
            direction=direction,
            value=asked[0][0],
            date=asked[0][2],
        )
    else:
        headline = w.t("focus.yes_many", period=period, count=w.count(len(asked)))
    details = []
    shown = (
        format_period(baseline["start"], baseline["end"], w.locale)
        if baseline.get("start") and baseline.get("end")
        else None
    )
    if "value" in focus:  # one asked period with rows: its own value first
        key = "focus.value_baseline" if shown else "focus.value"
        details.append(w.t(key, period=period, value=w.v("focus.value"), baseline=shown or ""))
    elif shown:
        details.append(w.t("focus.baseline", baseline=shown))
    others = [cells[i][2] for i, r in enumerate(flagged) if not r.get("asked")][:3]
    if others:
        details.append(w.t("focus.others", dates=", ".join(others)))
    checked, total = focus.get("periods_checked") or 0, focus.get("periods_asked") or 0
    if 0 < checked < total:
        details.append(
            w.t(
                "focus.checked" if sales else "focus.checked_data",
                checked=w.v("focus.periods_checked"),
                asked=w.v("focus.periods_asked"),
                units=w.t(f"units.{grain}"),
            )
        )
    return headline, details


def _flagged_cells(w: _Writer, flagged: list[Mapping[str, Any]]) -> list[tuple[str, str, str]]:
    """(value, direction, date) as displayed, per flagged row (the display table's rows)."""
    table = w.result.display.table
    out: list[tuple[str, str, str]] = []
    for i, row in enumerate(flagged):
        cells = table.rows[i] if table is not None and i < len(table.rows) else []
        shown = dict(zip(table.columns, cells, strict=False)) if table is not None else {}
        out.append(
            (shown.get("value", DASH), str(row.get("direction") or "high"), shown.get("key", DASH))
        )
    return out


def _missing(w: _Writer) -> tuple[str, list[str]]:
    headline = w.t("missing.headline", columns=w.v("columns_with_missing"))
    details = [w.t("missing.detail", rows=w.v("rows"))]
    if w.v("derived_left_out") != DASH:
        one = w.v("derived_left_out") == "1"
        details.append(
            w.t("missing.derived.one" if one else "missing.derived", n=w.v("derived_left_out"))
        )
    return headline, details


def _duplicate(w: _Writer) -> tuple[str, list[str]]:
    headline = w.t(
        "duplicate.headline", duplicates=w.v("duplicate_rows"), percent=w.v("duplicate_pct")
    )
    return headline, [w.t("duplicate.detail", rows=w.v("rows"))]


def _overview(w: _Writer) -> tuple[str, list[str]]:
    derived = w.v("derived_column_count")
    if derived != DASH:
        headline = w.t(
            "overview.headline.derived.one"
            if derived == "1" and w.lang == "fr"
            else "overview.headline.derived",
            rows=w.v("row_count"),
            columns=w.v("column_count"),
            derived=derived,
        )
    else:
        headline = w.t("overview.headline", rows=w.v("row_count"), columns=w.v("column_count"))
    details = [
        w.t("overview.detail", missing=w.v("missing_cells"), duplicates=w.v("duplicate_rows"))
    ]
    if w.v("date_coverage.start") != DASH:
        details.append(
            w.t("overview.dates", start=w.v("date_coverage.start"), end=w.v("date_coverage.end"))
        )
    return headline, details


_BUILDERS: Mapping[str, Callable[[_Writer], tuple[str, list[str]]]] = {
    "aggregate_metric": _aggregate,
    "group_by_dimension": lambda w: _grouped(w, "group"),
    "top_bottom_n": lambda w: _grouped(w, "top"),
    "time_series_summary": _series,
    "compare_periods": _compare,
    "correlation_check": _correlation,
    "outlier_check": _outlier,
    "missingness_report": _missing,
    "duplicate_report": _duplicate,
    "dataset_overview": _overview,
}


def _within(text: str, words: int) -> bool:
    return count_words(text) <= words


def _rows_used(w: _Writer) -> str:
    """The rows behind the result; an outlier_check focus gives each side's own count, never
    the combined one (owner review, 2026-12-17)."""
    asked, base = w.values.get("focus.rows_used"), w.values.get("baseline.rows_used")
    if asked and base:
        return w.t("rows_used_focus", rows=asked, base=base)
    rows = w.count(w.result.row_count_used)
    undated = undated_warning(w.result.warnings)
    if undated is not None:
        return rows_used_text(undated, w.locale, w.count(undated.count or 0), rows)
    return w.t("rows_used", rows=rows)


def app_caveats(result: PresentedResult) -> list[str]:
    """Caveats the app writes itself, first in every answer (AI or templated): rows without a
    date, rows a money column added by Enrich leaves out (an empty input), then for calendar
    groups the holiday caveat and the days without sales."""
    locale = result.display.locale
    found = [*blank_caveats(result.warnings, locale, format_count), *calendar_caveats(result)]
    undated = undated_warning(result.warnings)
    if undated is None:
        return found
    return [undated_caveat(undated, locale, format_count(undated.count, locale)), *found]


def app_details(result: PresentedResult) -> list[str]:
    """Details the app writes itself, first in every answer: that per-day values are averages
    per day with recorded sales, and why."""
    detail = per_day_detail(result)
    return [detail] if detail else []


def with_app_caveats(answer: StructuredAnswer, result: PresentedResult) -> StructuredAnswer:
    """The answer with the app's details and caveats first; an AI caveat about the same
    undated rows (it names their count and a date) or the same holidays (their count and a
    holiday word) is dropped as a repeat; at most MAX_DETAILS details and MAX_CAVEATS caveats
    in all."""
    details = app_details(result)
    if details:
        answer = answer.model_copy(update={"details": [*details, *answer.details][:MAX_DETAILS]})
    own = app_caveats(result)
    if not own:
        return answer
    undated = undated_warning(result.warnings)
    count = format_count(undated.count, result.display.locale) if undated else ""
    column = undated.column if undated else None
    holidays = holiday_count(result)
    blanks = _blank_counts(result)
    others = [
        c
        for c in answer.caveats
        if not _repeats_undated(c, count, column)
        and not _repeats_holidays(c, holidays)
        and not _repeats_blank(c, blanks)
    ]
    return answer.model_copy(update={"caveats": [*own, *others][:MAX_CAVEATS]})


def with_notes(answer: StructuredAnswer, notes: Sequence[str]) -> StructuredAnswer:
    """The answer with the app's period notes first among its caveats (relative periods cut
    to the same days, a period that starts before the data), at most MAX_CAVEATS in all."""
    if not notes:
        return answer
    others = [c for c in answer.caveats if c not in notes]
    return answer.model_copy(update={"caveats": [*notes, *others][:MAX_CAVEATS]})


_NO_WORDS = r"(?:(?:no|without|missing|sans|pas\s+de|aucune)\s+|pas\s+d')"
_ARTICLE = r"(?:(?:a|an|the|la|le|une|un)\s+|l')?"


@lru_cache(maxsize=64)
def _no_date(column: str | None) -> re.Pattern[str]:
    """ "no date", or "no" followed by the date column's name: readable ("transaction date"),
    as the explanation call sees it, or raw ("transaction_date"); English and French."""
    names = ["dates?"]
    if column:
        spellings = {readable_lower(column), column.lower()}
        names += [r"\s+".join(re.escape(w) for w in s.split()) for s in sorted(spellings) if s]
    return re.compile(
        rf"(?<!\w){_NO_WORDS}{_ARTICLE}(?:{'|'.join(names)})(?!\w)|(?<!\w)undated(?!\w)",
        re.IGNORECASE,
    )


def _repeats_undated(caveat: str, count: str, column: str | None = None) -> bool:
    """An AI caveat about the same rows: it names their count as a whole number and says they
    have no date ("60 rows have no date", "60 rows with no transaction date", "60 lignes sans
    date"). A caveat about another column with the same count stays."""
    if not count:
        return False
    # Not part of a longer number ("1,060", "1 060"): no digit, separator or space-digit next.
    whole = re.search(rf"(?<![\w.,])(?<!\d\s){re.escape(count)}(?![\w.,])(?!\s\d)", caveat)
    return whole is not None and _no_date(column).search(caveat) is not None


def _blank_counts(result: PresentedResult) -> list[str]:
    locale = result.display.locale
    return [
        format_count(w.count, locale)
        for w in result.warnings
        if w.code == "derived_blank" and w.count
    ]


def _repeats_blank(caveat: str, counts: list[str]) -> bool:
    """An AI caveat repeating the app's rows-left-out caveat: it names the same count as a
    whole number with "not included", "left out" or "excluded" (or the French words)."""
    for count in counts:
        whole = re.search(rf"(?<![\w.,])(?<!\d\s){re.escape(count)}(?![\w.,])(?!\s\d)", caveat)
        if whole is not None and _LEFT_OUT.search(caveat) is not None:
            return True
    return False


_LEFT_OUT = re.compile(
    r"not included|left out|excluded|pas incluses?|exclues?|écartées?|sans", re.IGNORECASE
)
_HOLIDAY_WORD = re.compile(r"(?<!\w)(?:holidays?|fériée?s?)(?!\w)", re.IGNORECASE)


def _repeats_holidays(caveat: str, count: str) -> bool:
    """An AI caveat repeating the app's few-holidays caveat: it names the number of holiday
    days as a whole number and says holiday ("Only 12 public holiday days are included"). A
    caveat with another count stays."""
    if not count:
        return False
    whole = re.search(rf"(?<![\w.,])(?<!\d\s){re.escape(count)}(?![\w.,])(?!\s\d)", caveat)
    return whole is not None and _HOLIDAY_WORD.search(caveat) is not None


def templated_answer(result: PresentedResult) -> StructuredAnswer:
    """The templated answer for a presented result (explanation_source = "template")."""
    w = _Writer(result)
    headline, details = _BUILDERS[result.tool_name](w)
    if result.status == "empty":
        details = [w.t("empty")]
    if result.date_range is not None and result.display.date_range:
        details.append(w.t("period", period=result.display.date_range))
    details.append(_rows_used(w))
    own = app_details(result)
    # The app's detail first; then the latest of the others, so the period and the rows used
    # stay when the detail count would pass MAX_DETAILS.
    details = [*own, *details[-(MAX_DETAILS - len(own)) :]] if own else details
    if not _within(headline, HEADLINE_WORDS):
        headline = w.t("aggregate.headline", metric=w.t("metric"), value=DASH)
    details = [d for d in details if _within(d, DETAIL_WORDS)][:3]
    codes = [c for c in dict.fromkeys(warning.code for warning in result.warnings)]
    # The app's own caveats come first (app_caveats).
    codes = [c for c in codes if c not in ("undated_rows", "derived_blank")]
    caveats = [*app_caveats(result), *(w.t(f"warning.{code}") for code in codes)]
    caveats = [c for c in caveats if _within(c, CAVEAT_WORDS)][:MAX_CAVEATS]
    return StructuredAnswer(
        headline=headline, details=details, caveats=caveats, explanation_source="template"
    )


# ----- fallback texts when routing gives no usable tool call (step 5.1b) -----

_FALLBACK: Mapping[str, Mapping[str, str]] = {
    "en": {
        "rephrase": "I couldn't match this question to an analysis. Could you rephrase it, "
        "naming the measure (for example sales) and the period?",
        "decline": "I can't help with this request.",
        "decline.alternative": "Try a question about totals, trends or rankings in this dataset.",
        "outside.reason": "There is no data for {periods}. The data covers {first} to {last}.",
        "outside.and": " and ",
        "outside.alternative": "Try a period within those dates.",
        "blank.reason": "Rows without a {column} can't be selected in a question yet.",
        "blank.alternative": 'Ask for totals by {column}: the "{label}" row shows them.',
        "literal.ends": "Your data ends on {last}, so there is nothing for {word}. What would "
        "you like to check?",
        "literal.covers": "Your data covers {first} to {last}, so there is nothing for {word}. "
        "What would you like to check?",
        "literal.day": "{period} (latest day)",
        "literal.week": "{period} (latest 7 days)",
        "literal.today": "today",
        "literal.yesterday": "yesterday",
        "literal.this_week": "this week",
        "relative.ends": "Your data ends on {last}, so there is no data for {periods}.",
        "relative.covers": "Your data covers {first} to {last}, so there is no data for {periods}.",
        "relative.ask": " What would you like to check?",
        "relative.or": " or ",
        "relative.named": "{word} ({dates})",
        "relative.compare": "Compare {a} with {b}",
        "relative.latest": "{period} ({unit})",
        "relative.latest_full": "{period} ({unit})",
        "relative.latest_days": "{period} (latest {n} days)",
        "latest.day": "latest day",
        "latest.week": "latest week",
        "latest.month": "latest month",
        "latest.quarter": "latest quarter",
        "latest.year": "latest year",
        "latest_full.week": "latest full week",
        "latest_full.month": "latest full month",
        "latest_full.quarter": "latest full quarter",
        "latest_full.year": "latest full year",
        "word.current.day": "today",
        "word.current.week": "this week",
        "word.current.month": "this month",
        "word.current.quarter": "this quarter",
        "word.current.year": "this year",
        "word.last.day": "yesterday",
        "word.last.week": "last week",
        "word.last.month": "last month",
        "word.last.quarter": "last quarter",
        "word.last.year": "last year",
        "word.same_days.day": "yesterday",
        "word.same_days.week": "the same days last week",
        "word.same_days.month": "the same days last month",
        "word.same_days.quarter": "the same days last quarter",
        "word.same_days.year": "the same days last year",
        "word.before_last.day": "the day before yesterday",
        "word.before_last.week": "the week before",
        "word.before_last.month": "the month before",
        "word.before_last.quarter": "the quarter before",
        "word.before_last.year": "the year before",
        "word.year_earlier.month": "the same month a year earlier",
        "word.year_earlier.quarter": "the same quarter a year earlier",
        "word.days": "the last {n} days",
        "word.days_before": "the {n} days before",
        "note.same_days": "Same days compared, {a} and {b}: your data ends on {last}.",
        "note.same_days.short": "Both periods cover the same days only: your data ends on {last}.",
        "note.starts": "{period} is incomplete: your data starts on {first}.",
    },
    "fr": {
        "rephrase": "Je n'ai pas pu associer cette question à une analyse. Pouvez-vous la "
        "reformuler en précisant la mesure (par exemple les ventes) et la période?",
        "decline": "Je ne peux pas répondre à cette demande.",
        "decline.alternative": "Essayez une question sur des totaux, des tendances ou des "
        "classements dans ce jeu de données.",
        "outside.reason": "Il n'y a aucune donnée pour la période {periods}. Les données "
        "couvrent du {first} au {last}.",
        "outside.and": " ni pour la période ",
        "outside.alternative": "Essayez une période comprise dans ces dates.",
        "blank.reason": "Les lignes sans {column} ne peuvent pas encore être sélectionnées "
        "dans une question.",
        "blank.alternative": "Demandez les totaux par {column} : la ligne « {label} » les montre.",
        "literal.ends": "Vos données s'arrêtent au {last} : il n'y a donc rien pour {word}. "
        "Que voulez-vous vérifier?",
        "literal.covers": "Vos données couvrent du {first} au {last} : il n'y a donc rien pour "
        "{word}. Que voulez-vous vérifier?",
        "literal.day": "{period} (dernier jour)",
        "literal.week": "{period} (7 derniers jours)",
        "literal.today": "aujourd'hui",
        "literal.yesterday": "hier",
        "literal.this_week": "cette semaine",
        "relative.ends": "Vos données s'arrêtent au {last} : il n'y a donc aucune donnée pour "
        "{periods}.",
        "relative.covers": "Vos données couvrent du {first} au {last} : il n'y a donc aucune "
        "donnée pour {periods}.",
        "relative.ask": " Que voulez-vous vérifier?",
        "relative.or": " ni pour ",
        "relative.named": "{word} ({dates})",
        "relative.compare": "Comparer {a} avec {b}",
        "relative.latest": "{period} ({unit})",
        "relative.latest_full": "{period} ({unit})",
        "relative.latest_days": "{period} ({n} derniers jours)",
        "latest.day": "dernier jour",
        "latest.week": "dernière semaine",
        "latest.month": "dernier mois",
        "latest.quarter": "dernier trimestre",
        "latest.year": "dernière année",
        "latest_full.week": "dernière semaine complète",
        "latest_full.month": "dernier mois complet",
        "latest_full.quarter": "dernier trimestre complet",
        "latest_full.year": "dernière année complète",
        "word.current.day": "aujourd'hui",
        "word.current.week": "cette semaine",
        "word.current.month": "ce mois-ci",
        "word.current.quarter": "ce trimestre",
        "word.current.year": "cette année",
        "word.last.day": "hier",
        "word.last.week": "la semaine dernière",
        "word.last.month": "le mois dernier",
        "word.last.quarter": "le trimestre dernier",
        "word.last.year": "l'année dernière",
        "word.same_days.day": "hier",
        "word.same_days.week": "les mêmes jours la semaine dernière",
        "word.same_days.month": "les mêmes jours le mois dernier",
        "word.same_days.quarter": "les mêmes jours le trimestre dernier",
        "word.same_days.year": "les mêmes jours l'année dernière",
        "word.before_last.day": "avant-hier",
        "word.before_last.week": "la semaine d'avant",
        "word.before_last.month": "le mois d'avant",
        "word.before_last.quarter": "le trimestre d'avant",
        "word.before_last.year": "l'année d'avant",
        "word.year_earlier.month": "le même mois un an plus tôt",
        "word.year_earlier.quarter": "le même trimestre un an plus tôt",
        "word.days": "les {n} derniers jours",
        "word.days_before": "les {n} jours précédents",
        "note.same_days": "Mêmes jours comparés, {a} et {b} : vos données s'arrêtent au {last}.",
        "note.same_days.short": "Les deux périodes couvrent les mêmes jours : vos données "
        "s'arrêtent au {last}.",
        "note.starts": "La période {period} est incomplète : vos données commencent le {first}.",
    },
}
LITERAL_KINDS = ("today", "yesterday", "this_week")
LATEST_DAYS = 7


def _language(locale: str) -> str:
    return "fr" if locale.startswith("fr") else "en"


def fallback_text(key: str, locale: str) -> str:
    """A fixed message in the business locale's language (English or French)."""
    return _FALLBACK[_language(locale)][key]


def outside_data_text(
    periods: Sequence[tuple[date, date]], data_start: date, data_end: date, locale: str
) -> tuple[str, str]:
    """The app's own reply when a period lies wholly outside the data (TD-057): the reason
    (each period outside, and the dates the data covers) and the suggestion. Dates are
    formatted by format.py in the business locale."""
    text = _FALLBACK[_language(locale)]
    named = text["outside.and"].join(format_period(start, end, locale) for start, end in periods)
    reason = text["outside.reason"].format(
        periods=named,
        first=format_date(data_start, locale),
        last=format_date(data_end, locale),
    )
    return reason, text["outside.alternative"]


def blank_filter_text(column: str, locale: str) -> tuple[str, str]:
    """The app's own reply to a filter on the blank group's label (TD-078): the reason and
    the suggestion, naming the column in words and the label as the website shows it."""
    text = _FALLBACK[_language(locale)]
    name = readable_lower(column)
    label = blank_label(column, locale)
    return (
        text["blank.reason"].format(column=name),
        text["blank.alternative"].format(column=name, label=label),
    )


def literal_options(data_start: date, data_end: date) -> list[tuple[date, date]]:
    """The periods the literal-day reply offers: the latest day and the latest 7 days of the
    data (clipped to its first date); one when both are the same dates."""
    week_start = max(data_start, data_end - timedelta(days=LATEST_DAYS - 1))
    periods = [(data_end, data_end), (week_start, data_end)]
    return list(dict.fromkeys(periods))


def literal_label(period: tuple[date, date], locale: str) -> str:
    """A button of the literal-day reply, such as "Nov 30, 2026 (latest day)"."""
    start, end = period
    text = _FALLBACK[_language(locale)]
    if start == end:
        return text["literal.day"].format(period=format_date(end, locale))
    return text["literal.week"].format(period=format_period(start, end, locale))


def literal_day_text(
    kind: str, period: tuple[date, date], data_start: date, data_end: date, locale: str
) -> tuple[str, list[str]]:
    """The app's own reply when "today", "yesterday" or "this week" (kind) lies wholly outside
    the data (owner decision 2026-12-16): where the data ends, and buttons for the latest day
    and the latest 7 days. It names no figure, only dates, in the business locale."""
    text = _FALLBACK[_language(locale)]
    word = text[f"literal.{kind}"]
    last = format_date(data_end, locale)
    if period[1] < data_start:
        first = format_date(data_start, locale)
        question = text["literal.covers"].format(first=first, last=last, word=word)
    else:
        question = text["literal.ends"].format(last=last, word=word)
    options = [literal_label(p, locale) for p in literal_options(data_start, data_end)]
    return question, options


def literal_text(key: str, language: str) -> str:
    """One literal-day text ("literal.ends", "literal.today", ...) in "en" or "fr"."""
    return _FALLBACK[language][key]


# ----- relative periods: the real calendar (owner decision 2026-12-28) -----

Period = tuple[date, date]
_WHOLE_UNITS = ("month", "quarter", "year")


def period_text(period: Period, unit: str | None, locale: str) -> str:
    """A period as the replies and labels name it: "November 2026", "Q4 2026", "2025" for a
    whole month, quarter or year; one date for a day; otherwise "Oct 1–Nov 30, 2026"."""
    start, end = period
    if unit in _WHOLE_UNITS:
        whole = unit_start(start, unit) == start and unit_end(start, unit) == end  # type: ignore[arg-type]
        label = format_period_label(start, unit, locale) if whole else None
        if label is not None:
            return label
    if start == end:
        return format_date(end, locale)
    return format_period(start, end, locale)


def relative_word(shape: str, unit: str | None, n: int | None, locale: str) -> str:
    """The words for a relative period in the business locale's language ("this month",
    "le mois dernier", "the last 30 days")."""
    text = _FALLBACK[_language(locale)]
    if unit is None:
        return text[f"word.{shape}"].format(n=format_count(n or 0, locale))
    return text[f"word.{shape}.{unit}"]


def relative_reply(
    missing: Sequence[tuple[str, Period]],
    data_start: date,
    data_end: date,
    locale: str,
    *,
    covers: bool,
    ask: bool,
) -> str:
    """The app's own reply when relative periods have no data: which periods (their words and
    dates), and where the data ends (and starts, when a period lies before it); "What would
    you like to check?" when a button follows. Dates only, never a figure."""
    text = _FALLBACK[_language(locale)]
    named = text["relative.or"].join(
        text["relative.named"].format(word=word, dates=format_period(start, end, locale))
        if start != end
        else text["relative.named"].format(word=word, dates=format_date(end, locale))
        for word, (start, end) in missing
    )
    last = format_date(data_end, locale)
    if covers:
        first = format_date(data_start, locale)
        reply = text["relative.covers"].format(first=first, last=last, periods=named)
    else:
        reply = text["relative.ends"].format(last=last, periods=named)
    return reply + (text["relative.ask"] if ask else "")


def relative_patterns(language: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
    """The two forms of the relative reply as patterns (groups first and last), so a click on
    its button can be recognised whatever dates it shows."""

    def pattern(key: str) -> re.Pattern[str]:
        body = re.escape(_FALLBACK[language][key])
        for name in ("first", "last"):
            body = body.replace(re.escape("{" + name + "}"), f"(?P<{name}>.+?)")
        ask = re.escape(_FALLBACK[language]["relative.ask"])
        body = body.replace(re.escape("{periods}"), ".+")
        return re.compile(f"^{body}(?:{ask})?$", re.DOTALL)

    return pattern("relative.ends"), pattern("relative.covers")


def relative_compare_label(a: Period, b: Period, unit: str | None, locale: str) -> str:
    """A comparison button: "Compare November 2026 with October 2026"."""
    text = _FALLBACK[_language(locale)]
    return text["relative.compare"].format(
        a=period_text(a, unit, locale), b=period_text(b, unit, locale)
    )


def relative_single_label(
    period: Period, unit: str | None, locale: str, *, full: bool, n: int | None = None
) -> str:
    """A single-period button: "November 2026 (latest month)", "Q3 2026 (latest full
    quarter)", "Nov 2–Dec 1, 2026 (latest 30 days)"."""
    text = _FALLBACK[_language(locale)]
    shown = period_text(period, unit, locale)
    if unit is None:
        return text["relative.latest_days"].format(period=shown, n=format_count(n or 0, locale))
    kind = "latest_full" if full and unit != "day" else "latest"
    return text[f"relative.{kind}"].format(period=shown, unit=text[f"{kind}.{unit}"])


def same_days_note(data_end: date, a: Period, b: Period, locale: str) -> str:
    """The app's caveat when both periods were cut to the days that have data."""
    text = _FALLBACK[_language(locale)]
    last = format_date(data_end, locale)
    note = text["note.same_days"].format(
        last=last, a=period_text(a, None, locale), b=period_text(b, None, locale)
    )
    if _within(note, CAVEAT_WORDS):
        return note
    return text["note.same_days.short"].format(last=last)


def starts_note(period: Period, unit: str | None, data_start: date, locale: str) -> str:
    """The app's caveat for a period that starts before the data: it is incomplete."""
    text = _FALLBACK[_language(locale)]
    shown = period_text(period, unit, locale)
    return _sentence_start(
        text["note.starts"].format(period=shown, first=format_date(data_start, locale))
    )


def _sentence_start(text: str) -> str:
    return text[:1].upper() + text[1:]
