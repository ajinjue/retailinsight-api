"""App-written texts for rows without a date and for a blank group (fix/undated-rows).

These sentences are written by the app, never left to the model: the undated-rows caveat comes
first in every answer's caveats (AI or templated), the panel note sits under "Rows used", and
the blank label names the group of rows whose grouping value is missing. Numbers are formatted
by format_count for the business locale.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.analytics.blank import BLANK_LABEL_FR, blank_label_en
from app.analytics.contract import ToolWarning

# (key, singular): English and French, one sentence each.
_TEXT: Mapping[str, Mapping[tuple[str, bool], str]] = {
    "en": {
        ("caveat.excluded", False): "{n} rows have no date and are not included.",
        ("caveat.excluded", True): "{n} row has no date and is not included.",
        ("caveat.included", False): "Includes {n} rows that have no date.",
        ("caveat.included", True): "Includes {n} row that has no date.",
        ("note.excluded", False): "{n} rows without a date are left out.",
        ("note.excluded", True): "{n} row without a date is left out.",
        ("note.included", False): "Includes {n} rows without a date.",
        ("note.included", True): "Includes {n} row without a date.",
        ("rows.excluded", False): "Based on {rows} rows ({n} rows without a date left out).",
        ("rows.excluded", True): "Based on {rows} rows ({n} row without a date left out).",
        ("rows.included", False): "Based on {rows} rows, {n} of them without a date.",
        ("rows.included", True): "Based on {rows} rows, {n} of them without a date.",
    },
    "fr": {
        ("caveat.excluded", False): "{n} lignes n'ont pas de date et ne sont pas incluses.",
        ("caveat.excluded", True): "{n} ligne n'a pas de date et n'est pas incluse.",
        ("caveat.included", False): "Comprend {n} lignes sans date.",
        ("caveat.included", True): "Comprend {n} ligne sans date.",
        ("note.excluded", False): "{n} lignes sans date sont exclues.",
        ("note.excluded", True): "{n} ligne sans date est exclue.",
        ("note.included", False): "Comprend {n} lignes sans date.",
        ("note.included", True): "Comprend {n} ligne sans date.",
        ("rows.excluded", False): "Calculé sur {rows} lignes ({n} lignes sans date exclues).",
        ("rows.excluded", True): "Calculé sur {rows} lignes ({n} ligne sans date exclue).",
        ("rows.included", False): "Calculé sur {rows} lignes, dont {n} sans date.",
        ("rows.included", True): "Calculé sur {rows} lignes, dont {n} sans date.",
    },
}


def _lang(locale: str) -> str:
    return "fr" if locale.startswith("fr") else "en"


def undated_warning(warnings: Sequence[ToolWarning]) -> ToolWarning | None:
    """The result's undated_rows warning, if any (a tool adds at most one)."""
    return next((w for w in warnings if w.code == "undated_rows" and w.count), None)


def _text(kind: str, warning: ToolWarning, locale: str, count: str, **fields: str) -> str:
    state = "included" if warning.included else "excluded"
    return _TEXT[_lang(locale)][(f"{kind}.{state}", warning.count == 1)].format(n=count, **fields)


def undated_caveat(warning: ToolWarning, locale: str, count: str) -> str:
    """The answer caveat: "60 rows have no date and are not included." (count formatted)."""
    return _text("caveat", warning, locale, count)


def undated_note(warning: ToolWarning, locale: str, count: str) -> str:
    """The panel note under "Rows used": "Includes 60 rows without a date."."""
    return _text("note", warning, locale, count)


def rows_used_text(warning: ToolWarning, locale: str, count: str, rows: str) -> str:
    """The templated answer's rows detail when some rows have no date."""
    return _text("rows", warning, locale, count, rows=rows)


def blank_label(column: str, locale: str) -> str:
    """The label of the group whose value is missing: "(no category)"; "(non renseigné)" in
    French, without the column name, which may be in another language."""
    return BLANK_LABEL_FR if _lang(locale) == "fr" else blank_label_en(column)
