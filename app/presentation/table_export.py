"""The table an answer shows, as a CSV file (Phase 6 step 1).

The website shows a result's table with headings and, for unusual values (outlier_check),
a reshaped table that it builds itself (retailinsight-web src/lib/analyst-result.ts and
analyst-outlier.ts). The export must hold exactly what the user saw, so shown_table() ports
those rules: readable headings, the grouping's name for the first column, no "Asked" column
and a High or Low "Unusual?" column. A focus-mode outlier answer (one asked period against
its history) shows two tables; its export is one table with a "Period" column saying Asked or
Earlier (owner decision). The rules exist twice until the API sends the headings (TD-075).

The CSV keeps the presentation rule "CSV exports keep raw numbers (machine-readable)"
(owner, 2026-12-20): the same rows, columns and readable headings as the table, the unit
in each numeric heading ("Value (CAD)", "Change (%)"), numbers raw (format.raw_display:
dot decimal, no grouping or currency sign, percentages in percent units, whole counts),
dates ISO, text labels as shown. Every cell is quoted; a cell starting with =, +, -, @,
tab or carriage return gets a leading single quote so a spreadsheet never runs it as a
formula, unless it is a plain raw number ("-2.3"). The file is UTF-8 with a BOM (Excel
shows French accents) and CRLF line ends.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal, TypeGuard

from babel import dates as babel_dates

from app.presentation.format import raw_display
from app.schemas.analysis import PresentedResult

Unusual = Literal["high", "low", "yes"]

_HEADINGS = {
    "key": "Category",
    "value": "Value",
    "rows": "Rows",
    "share_pct": "Share",
    "period_start": "Period",
    "rank": "Rank",
    "value_a": "Current",
    "value_b": "Previous",
    "pct_change": "Change %",
}
_AGGREGATIONS = {
    "sum": "Total",
    "mean": "Average",
    "median": "Median",
    "count": "Count",
    "count_distinct": "Distinct count",
    "min": "Minimum",
    "max": "Maximum",
}
_GRAINS = frozenset({"day", "week", "month", "quarter"})
_UNUSUAL_COLUMNS = ("direction", "outlier", "side", "unusual", "flag")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MISSING: Any = object()  # JavaScript's undefined (a key that is not there), unlike None (null)
DASH = "\u2014"


@dataclass(frozen=True)
class HeadedTable:
    headings: list[str]
    rows: list[list[str]]
    keys: list[str]  # the data key of each column ("" for one the website adds)


# ----- the website's naming rules (src/lib/analyst-result.ts) -----


def readable_key(key: str) -> str:
    """product_name -> "Product name" (display only)."""
    words = re.sub(r"[_-]+", " ", key)
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", words)
    words = re.sub(r"\s+", " ", words.strip()).lower()
    return words[:1].upper() + words[1:] if words else key


def column_heading(key: str) -> str:
    return _HEADINGS.get(key) or readable_key(key)


def _record(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _first(mapping: Mapping[str, Any], *names: str) -> Any:
    """JavaScript's a ?? b ?? c over mapping keys: the first that is neither missing nor null
    (the last one otherwise, possibly missing)."""
    value: Any = _MISSING
    for name in names:
        value = mapping.get(name, _MISSING)
        if value is not _MISSING and value is not None:
            return value
    return value


def _js_string(value: Any) -> str:
    """String(value) as JavaScript writes it, for the key types tools return."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _numeric(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool) and value == value


def grouping_dimension(result: PresentedResult) -> str | None:
    grouping = _record(result.grouping)
    if grouping is None:
        return None
    candidate = _first(grouping, "column", "dimension", "by")
    return candidate if isinstance(candidate, str) and candidate else None


def _result_x_label(result: PresentedResult) -> str | None:
    dimension = grouping_dimension(result)
    if dimension:
        return column_heading(dimension)
    grain = (_record(result.grouping) or {}).get("grain")
    return readable_key(grain) if grain in _GRAINS else None


def _table_headings(result: PresentedResult, columns: list[str]) -> list[str]:
    label = _result_x_label(result)
    x = result.chart_spec.x or "key"
    if label is None:
        return [column_heading(c) for c in columns]
    return [label if c == x else column_heading(c) for c in columns]


def _outlier_grain(result: PresentedResult) -> str | None:
    grain = (_record(result.grouping) or {}).get("grain")
    return grain if grain in _GRAINS else None


def _outlier_metric_label(result: PresentedResult) -> str | None:
    metric = result.metric
    if metric is None:
        return None
    name = column_heading(metric.column)
    return name if metric.agg == "sum" else f"{_AGGREGATIONS.get(metric.agg, metric.agg)} of {name}"


def _drawable(
    row: dict[str, Any] | None, x: str, y: str, chart_type: str, blank: str | None = None
) -> bool:
    """One getChartRows row check: its x and y are there and can be drawn. A null x is the
    blank group, drawn under its label when the result has one (display.blank_label)."""
    if row is None or x not in row or y not in row:
        return False
    if row[x] is None and (blank is None or chart_type == "line"):
        return False
    if chart_type == "line" and not (isinstance(row[x], str) and _ISO.match(row[x])):
        return False
    if row[y] is None:
        return chart_type == "line"
    return _numeric(row[y])


def _chart_rows(result: PresentedResult) -> list[dict[str, Any]] | None:
    """getChartRows: the rows a chart is drawn from, or None when any row cannot be drawn."""
    spec = result.chart_spec
    x, y = spec.x, spec.y
    data = _record(result.data) or {}
    source = data.get("values" if result.tool_name == "outlier_check" else "rows")
    if not x or not y or spec.type in ("kpi", "scatter", "table") or not source:
        return None
    if not isinstance(source, list):
        return None
    labels = result.display.point_labels
    rows: list[dict[str, Any]] = []
    for index, value in enumerate(source):
        row = _record(value)
        if row is None or not _drawable(row, x, y, spec.type, result.display.blank_label):
            return None
        point = labels[index] if index < len(labels) else None
        rows.append({**row, **({"__pointLabel": point} if point else {})})
    return rows[:1000]


# ----- unusual values (src/lib/analyst-outlier.ts) -----


def _direction(value: Any) -> Unusual | None:
    if not isinstance(value, str):
        return None
    if re.search(r"high|above|upper", value, re.IGNORECASE):
        return "high"
    return "low" if re.search(r"low|below|lower", value, re.IGNORECASE) else None


def _unusual_text(value: Any) -> str:
    return {"high": "High", "low": "Low", "yes": "Yes"}.get(value, "No") if value else "No"


def _bound(bounds: dict[str, Any] | None, names: tuple[str, ...]) -> float | None:
    for name in names:
        value = (bounds or {}).get(name)
        if _numeric(value):
            return float(value)
    return None


def _period_end(start: str, grain: str | None) -> str:
    if grain is None or grain == "day":
        return start
    year, month, day = (int(p) for p in start.split("-"))
    if grain == "week":
        return (date(year, month, day) + timedelta(days=6)).isoformat()
    total = year * 12 + (month - 1) + (1 if grain == "month" else 3)
    y, m0 = divmod(total, 12)
    return (date(y, m0 + 1, 1) + timedelta(days=day - 2)).isoformat()


def _flagged_keys(data: dict[str, Any], x: str) -> dict[str, Unusual | None]:
    flagged: dict[str, Unusual | None] = {}
    items = data.get("flagged")
    if not isinstance(items, list):
        return flagged
    for item in items:
        entry = _record(item)
        key = _first(entry, x, "key", "period_start") if entry is not None else item
        if isinstance(key, str) or _numeric(key):
            flagged[_js_string(key)] = _direction(
                _first(entry, "direction", "side") if entry is not None else _MISSING
            )
    return flagged


def _iso(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and _ISO.match(value) is not None


def _focus_of(data: dict[str, Any]) -> tuple[str, str] | None:
    raw = _record(data.get("focus")) or {}
    start, end = raw.get("start"), raw.get("end")
    return (start, end) if _iso(start) and _iso(end) else None


@dataclass(frozen=True)
class _OutlierView:
    grain: str | None
    x_label: str | None
    y_label: str | None
    rows: list[dict[str, Any]] | None
    focus: tuple[str, str] | None
    checked: bool


@dataclass(frozen=True)
class _Marker:
    """What outlierView needs to mark one chart row."""

    x: str
    y: str
    grain: str | None
    flagged: dict[str, Unusual | None]
    upper: float | None
    lower: float | None
    focus: tuple[str, str] | None

    def side(self, row: dict[str, Any], known: str | None) -> Unusual | None:
        side = _direction(row.get("direction"))
        if side is None and known is not None:
            side = self.flagged.get(known)
        value = row.get(self.y)
        if side is not None or not _numeric(value):
            return side
        if self.upper is not None and value > self.upper:
            return "high"
        return "low" if self.lower is not None and value < self.lower else None

    def mark(self, row: dict[str, Any]) -> dict[str, Any]:
        key = row.get(self.x)
        known = _js_string(key) if isinstance(key, str) or _numeric(key) else None
        extra: dict[str, Any] = {}
        if row.get("outlier") is True or (known is not None and known in self.flagged):
            extra["__unusual"] = self.side(row, known) or "yes"
        if self.focus is not None:
            extra["__asked"] = (
                _iso(key) and key <= self.focus[1] and _period_end(key, self.grain) >= self.focus[0]
            )
        return {**row, **extra}


def _outlier_view(result: PresentedResult) -> _OutlierView | None:
    if result.tool_name != "outlier_check":
        return None
    data = _record(result.data) or {}
    x = result.chart_spec.x or "key"
    grain = _outlier_grain(result)
    dimension = grouping_dimension(result)
    bounds = _record(data.get("bounds"))
    marker = _Marker(
        x=x,
        y=result.chart_spec.y or "value",
        grain=grain,
        flagged=_flagged_keys(data, x),
        upper=_bound(bounds, ("upper", "high", "upper_bound", "max")),
        lower=_bound(bounds, ("lower", "low", "lower_bound", "min")),
        focus=_focus_of(data),
    )
    chart = _chart_rows(result)
    return _OutlierView(
        grain=grain,
        x_label=grain.capitalize() if grain else column_heading(dimension) if dimension else None,
        y_label=_outlier_metric_label(result),
        rows=None if chart is None else [marker.mark(r) for r in chart],
        focus=marker.focus,
        checked="bounds" not in data or bounds is not None,
    )


@dataclass(frozen=True)
class _Status:
    """outlierTable's statusOf: the "Unusual?" text of one table row."""

    x: str
    source: list[Any] | None
    by_key: dict[str, Any]

    def of(self, index: int, cell: str | None) -> str | None:
        source = self.source
        entry = _record(source[index]) if source is not None and index < len(source) else None
        key = _first(entry, self.x, "key", "period_start") if entry is not None else _MISSING
        from_cell = _direction(cell)
        if from_cell:
            return _unusual_text(from_cell)
        if entry is not None and key is not _MISSING and _js_string(key) in self.by_key:
            return _unusual_text(self.by_key[_js_string(key)])
        if cell is None:
            return None
        if re.fullmatch(r"true|yes", cell, re.IGNORECASE):
            return "Yes"
        return "No" if re.fullmatch(r"false|no", cell, re.IGNORECASE) else cell


def _status_source(
    result: PresentedResult, view: _OutlierView, table_rows: int
) -> list[Any] | None:
    flagged = (_record(result.data) or {}).get("flagged")
    items = flagged if isinstance(flagged, list) else []
    if len(items) >= table_rows and all(_record(i) is not None for i in items):
        return items
    if view.rows is not None and len(view.rows) == table_rows:
        return view.rows
    return None


def _outlier_heading(
    result: PresentedResult, view: _OutlierView, column: str, is_unusual: bool
) -> str:
    x = result.chart_spec.x or "key"
    agg = result.metric.agg if result.metric is not None else None
    if is_unusual:
        return "Unusual?"
    if column == (result.chart_spec.y or "value") and agg != "sum" and view.y_label:
        return view.y_label
    if column in (x, "key") and view.x_label:
        return view.x_label
    return column_heading(column)


def _outlier_table(result: PresentedResult, view: _OutlierView) -> HeadedTable | None:
    table = result.display.table
    if table is None:
        return None
    x = result.chart_spec.x or "key"
    status = _Status(
        x=x,
        source=_status_source(result, view, len(table.rows)),
        by_key={_js_string(r.get(x, _MISSING)): r.get("__unusual") for r in view.rows or []},
    )
    keep = [(c, i) for i, c in enumerate(table.columns) if c.lower() != "asked"]
    unusual_at = next((p for p, (c, _) in enumerate(keep) if c.lower() in _UNUSUAL_COLUMNS), -1)
    added = [status.of(i, None) for i in range(len(table.rows))] if unusual_at < 0 else []
    append = unusual_at < 0 and bool(added) and all(v is not None for v in added)
    headings = [
        _outlier_heading(result, view, column, position == unusual_at)
        for position, (column, _) in enumerate(keep)
    ]
    rows: list[list[str]] = []
    for r, row in enumerate(table.rows):
        cells = [
            (status.of(r, row[i] if i < len(row) else "") or "")
            if position == unusual_at
            else (row[i] if i < len(row) else "")
            for position, (_, i) in enumerate(keep)
        ]
        rows.append(cells + ([added[r] or ""] if append else []))
    return HeadedTable(
        headings=headings + (["Unusual?"] if append else []),
        rows=rows,
        keys=[c for c, _ in keep] + ([""] if append else []),
    )


def _axis_date(value: Any, locale: str, monthly: bool) -> str:
    """formatDateAxisTick: an ISO date as a short date (or month), in the answer's locale."""
    if not isinstance(value, str):
        return ""
    if not _ISO.match(value):
        return value
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return value
    skeleton = "yMMM" if monthly else "yMMMd"
    return str(babel_dates.format_skeleton(skeleton, day, locale=locale.replace("-", "_")))


def _focus_table(result: PresentedResult, view: _OutlierView, *, raw: bool) -> HeadedTable | None:
    """The two on-screen tables (asked period, unusual earlier periods) as one, with a Period
    column saying which (owner decision). Raw: ISO dates and raw values."""
    if view.focus is None or view.rows is None:
        return None
    x = result.chart_spec.x or "key"
    y = result.chart_spec.y or "value"
    monthly = view.grain in ("month", "quarter")
    locale = result.display.locale

    def point(row: dict[str, Any], earlier: bool) -> list[str]:
        status = _unusual_text(row.get("__unusual")) if earlier or view.checked else "Not checked"
        key = row.get(x)
        return [
            (key if isinstance(key, str) else "") if raw else _axis_date(key, locale, monthly),
            row.get("__pointLabel") or ("" if raw else DASH),
            status,
            "Earlier" if earlier else "Asked",
        ]

    asked = [point(r, False) for r in view.rows if r.get("__asked")]
    earlier = [point(r, True) for r in view.rows if not r.get("__asked") and r.get("__unusual")]
    return HeadedTable(
        headings=[view.x_label or "Period", view.y_label or "Value", "Unusual?", "Period"],
        rows=asked + earlier,
        keys=[x, y, "", ""],
    )


def _with_raw_cells(result: PresentedResult) -> tuple[PresentedResult, dict[str, str]]:
    """The result with its table and point labels as raw text (format.raw_display), the same
    rows and column order as its display table, and each numeric key's unit.

    The column order comes from display.table.columns: the data rows' key order is not kept
    by a saved answer (PostgreSQL jsonb reorders object keys)."""
    raw = raw_display(result)
    shown = result.display.table
    table = None
    if raw.table is not None and shown is not None:
        at = {column: i for i, column in enumerate(raw.table.columns)}
        rows = [
            [row[at[c]] if c in at and at[c] < len(row) else "" for c in shown.columns]
            for row in raw.table.rows[: len(shown.rows)]
        ]
        table = raw.table.model_copy(update={"columns": list(shown.columns), "rows": rows})
    display = result.display.model_copy(update={"table": table, "point_labels": raw.point_labels})
    return result.model_copy(update={"display": display}), raw.units


def shown_table(result: PresentedResult, *, raw: bool = False) -> HeadedTable | None:
    """The table the website shows for this result, or None when it shows none.

    raw (the CSV export): the same rows and columns with raw values (format.raw_display:
    dot decimals, no grouping or currency sign, percentages in percent units, ISO dates) and
    the unit in each numeric column's heading ("Value (CAD)", "Share (%)")."""
    if result.status != "ok":
        return None
    units: dict[str, str] = {}
    if raw:
        result, units = _with_raw_cells(result)
    table = _shown(result, raw=raw)
    if table is None or not units:
        return table
    headings = [
        f"{heading.removesuffix(' %')} ({units[key]})" if key in units else heading
        for heading, key in zip(table.headings, table.keys, strict=True)
    ]
    return HeadedTable(headings=headings, rows=table.rows, keys=table.keys)


def _shown(result: PresentedResult, *, raw: bool) -> HeadedTable | None:
    view = _outlier_view(result)
    if view is not None and view.focus is not None and view.rows is not None:
        return _focus_table(result, view, raw=raw)
    if view is not None:
        return _outlier_table(result, view)
    table = result.display.table
    if table is None:
        return None
    return HeadedTable(
        headings=_table_headings(result, table.columns),
        rows=[list(r) for r in table.rows],
        keys=list(table.columns),
    )


def uses_display_table(result: PresentedResult) -> bool:
    """Whether shown_table() is built from display.table (so its row cap applies)."""
    view = _outlier_view(result)
    return not (view is not None and view.focus is not None and view.rows is not None)


# ----- formula protection and the file -----

_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")
# The export's own numbers (format.raw_number): an optional minus, digits, a dot decimal.
_PLAIN_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
# A spreadsheet that splits on ";" or tab (Excel where the list separator is ";", as in
# fr-CA) could start a new cell inside one: such a cell is protected too (security review M1),
# and every cell is quoted, so a separator inside it never splits it.
_INNER_START = re.compile(r"[;,\t]\s*[=+\-@\t\r]")


def protect_cell(cell: str) -> str:
    """A leading single quote on a cell a spreadsheet could read as a formula; a plain raw
    number ("-2.3", "-4232.86") is a number, not a formula."""
    if cell.startswith(_TRIGGERS) and not _PLAIN_NUMBER.fullmatch(cell):
        return "'" + cell
    if _INNER_START.search(cell):
        return "'" + cell
    return cell


def to_csv(table: HeadedTable) -> bytes:
    """UTF-8 with a BOM, CRLF line ends, every cell quoted and protected."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    for row in [table.headings, *table.rows]:
        writer.writerow([protect_cell(c) for c in row])
    return ("\ufeff" + out.getvalue()).encode("utf-8")
