"""An independent, deliberately simple check of the numbers in an answer.

It never imports app/ai/grounding.py, so it can disagree with the app's grounding check, and
every disagreement is listed for the owner's review. It reads the display strings of the
presented result (what users see in the KPI card, table and chart) and:

- grounded: every number in the text has the value of a number shown in the result (or in the
  question, or a count of the shown rows), compared as decimals, ignoring sign;
- formatted: every number in the text is written exactly as the result writes it in the
  business locale (digits, separators and decimals; en-CA "1,234.50", fr-CA "1 234,50");
- states_fact: an answer about one value states it, and one about a ranking names the first
  item (the expected value; the numbers check has already compared the result with the key).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from app.presentation.format import format_count

# Spaces a formatter may put inside or around a number.
_SPACES = "    "
# A number: digits with optional thousands groups (comma, period or a space) and decimals.
# Not glued to a letter or digit on the left ("Q3", "v2", "x1" are not numbers here).
_NUMBER = re.compile(
    r"(?<![\w.,])"
    r"(?P<core>\d{1,3}(?:(?:,|\.|[    ])\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
    r"(?![\w])"
)
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def _normal_spaces(text: str) -> str:
    return "".join(" " if ch in _SPACES else ch for ch in text)


def cores(text: str) -> list[str]:
    """The number cores in a text (digits and separators, spaces normalised), ISO dates
    excluded (they are compared as whole dates)."""
    text = _ISO_DATE.sub(" ", _normal_spaces(text))
    return [m.group("core").rstrip(" ") for m in _NUMBER.finditer(text)]


def value(core: str, locale: str) -> Decimal | None:
    """The value of a core read in the locale's convention (None if it does not fit)."""
    if locale.startswith("fr"):
        if "." in core and "," in core:
            return None
        text = core.replace(" ", "").replace(",", ".")
        if "," not in core and re.fullmatch(r"\d{1,3}(?:\.\d{3})+", core):
            return None  # 1.234 is not a French number
    else:
        if " " in core or re.search(r",\d{1,2}$", core) or re.search(r",\d{4,}", core):
            return None
        text = core.replace(",", "")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def display_strings(presented: dict[str, Any]) -> list[str]:
    """Every display string of a presented result (values, KPI, table, chart labels, period)."""
    display = presented.get("display") or {}
    found: list[str] = [str(v) for v in (display.get("values") or {}).values()]
    kpi = display.get("kpi") or {}
    found += [str(v) for v in kpi.values() if isinstance(v, str)]
    table = display.get("table") or {}
    for row in table.get("rows") or []:
        found += [str(cell) for cell in row]
    found += [str(label) for label in display.get("point_labels") or []]
    if display.get("date_range"):
        found.append(str(display["date_range"]))
    return found


@dataclass
class NumbersReport:
    numbers: list[str] = field(default_factory=list)
    ungrounded: list[str] = field(default_factory=list)
    unformatted: list[str] = field(default_factory=list)
    states_fact: bool | None = None  # None when the tool has no single expected fact

    @property
    def grounded(self) -> bool:
        return not self.ungrounded

    @property
    def formatted(self) -> bool:
        return not self.unformatted


def _counts(presented: dict[str, Any], locale: str) -> list[str]:
    """Counts the answer may state although no cell shows them (rows used, rows shown),
    written by the app's formatter in the business locale."""
    display = presented.get("display") or {}
    table = display.get("table") or {}
    counts = [presented.get("row_count_used")]
    if table:
        rows = len(table.get("rows") or [])
        counts.append(rows)
        # The groups not shown ("the other 115 products"): all groups minus the rows shown.
        written = cores(str((display.get("values") or {}).get("groups", "")))
        groups = value(written[0], locale) if len(written) == 1 else None
        if groups is not None and groups == groups.to_integral_value() and groups > rows:
            counts.append(int(groups) - rows)
    return [format_count(c, locale) for c in counts if isinstance(c, int)]


def _fact(presented: dict[str, Any]) -> tuple[str, str] | None:
    """("number", display string) or ("key", first item) the answer must state, if any."""
    tool = presented.get("tool_name")
    display = presented.get("display") or {}
    values = display.get("values") or {}
    table = display.get("table") or {}
    singles = {
        "aggregate_metric": "value",
        "correlation_check": "coefficient",
        "duplicate_report": "duplicate_rows",
        "dataset_overview": "row_count",
        "missingness_report": "columns_with_missing",
        "compare_periods": "period_a.value",
    }
    if tool in singles and singles[tool] in values:
        return "number", str(values[singles[tool]])
    if tool in ("group_by_dimension", "top_bottom_n") and table.get("rows"):
        column = (table.get("columns") or []).index("key") if "key" in table["columns"] else 0
        return "key", str(table["rows"][0][column])
    return None


def check_numbers(
    texts: Sequence[str], presented: dict[str, Any], question: str = ""
) -> NumbersReport:
    """Every number in texts against the presented result's display strings."""
    locale = (presented.get("display") or {}).get("locale", "en-CA")
    shown = display_strings(presented)
    shown_cores = {c for s in shown for c in cores(s)}
    counted = {c for text in _counts(presented, locale) for c in cores(text)}
    allowed_cores = shown_cores | set(cores(question)) | counted
    allowed_values = {v for c in allowed_cores if (v := value(c, locale)) is not None}
    allowed_values |= {abs(v) for v in allowed_values}
    report = NumbersReport()
    data_text = str(presented.get("data"))
    joined = "\n".join(texts)
    checked, wrong_dates = split_dates(joined, presented, question)
    report.ungrounded += wrong_dates
    for iso in _ISO_DATE.findall(checked):
        if iso not in data_text and iso not in question:
            report.ungrounded.append(iso)
    for core in cores(checked):
        report.numbers.append(core)
        number = value(core, locale)
        if number is None or abs(number) not in allowed_values:
            report.ungrounded.append(core)
        if core not in allowed_cores:
            report.unformatted.append(core)
    report.states_fact = _states_fact(joined, presented, locale)
    return report


def _states_fact(text: str, presented: dict[str, Any], locale: str) -> bool | None:
    fact = _fact(presented)
    if fact is None:
        return None
    kind, expected = fact
    if kind == "key":
        return expected.casefold() in _normal_spaces(text).casefold()
    wanted = [v for c in cores(expected) if (v := value(c, locale)) is not None]
    found = {value(c, locale) for c in cores(text)}
    return bool(wanted) and all(w in found for w in wanted)


# ----- dates written in words (scoring version 2) -----

_EN_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}  # fmt: skip
_FR_MONTHS = {
    "janv": 1, "janvier": 1, "févr": 2, "février": 2, "mars": 3, "avr": 4, "avril": 4,
    "mai": 5, "juin": 6, "juil": 7, "juill": 7, "juillet": 7, "août": 8, "sept": 9,
    "septembre": 9, "oct": 10, "octobre": 10, "nov": 11, "novembre": 11, "déc": 12,
    "décembre": 12,
}  # fmt: skip
_DASH = r"\s*[\u2013\u2014-]\s*"
# "Jul 1, 2026", "Jul 1\u20135, 2026", "Jul 1\u2013Sep 30, 2026", "the Aug 10 week"
# Only whole month names or abbreviations count as months: "Marketplace 12" or "Decor 4" is
# not a date (code review of scoring version 3).
_EN_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)(?![A-Za-z])\.?"
)
_EN_DATE = re.compile(
    rf"\b(?P<m1>{_EN_MONTH})\s+(?P<d1>\d{{1,2}})\b"
    rf"(?:{_DASH}(?:(?P<m2>{_EN_MONTH})\s+)?"
    r"(?P<d2>\d{1,2})\b)?(?:,\s*(?P<y>\d{4})\b)?"
)
_FR_MONTH = (
    r"(?P<m{n}>janv(?:ier)?|févr(?:ier)?|mars|avr(?:il)?|mai|juin|juil(?:l(?:et)?)?|août"
    r"|sept(?:embre)?|oct(?:obre)?|nov(?:embre)?|déc(?:embre)?)(?![a-zéû])\.?"
)
# "1 oct. 2026", "1\u201331 oct. 2026", "1er juin 2025"
_FR_DATE = re.compile(
    r"(?<![\w.,])(?P<d1>\d{1,2})(?:er)?"
    rf"(?:\s+{_FR_MONTH.format(n=1)})?{_DASH}(?P<d2>\d{{1,2}})(?:er)?\s+{_FR_MONTH.format(n=2)}"
    r"(?:\s+(?P<y>\d{4}))?"
    r"|(?<![\w.,])(?P<d3>\d{1,2})(?:er)?\s+" + _FR_MONTH.format(n=3) + r"(?:\s+(?P<y3>\d{4}))?"
)


def _iso(value: object) -> date | None:
    if isinstance(value, str) and _ISO_DATE.fullmatch(value):
        return date.fromisoformat(value)
    return None


def _collect(node: Any, spans: list[tuple[date, date]], singles: set[date]) -> None:
    """Every {start, end} pair (a span) and every other ISO date (a single date) in node."""
    if isinstance(node, dict):
        low, high = _iso(node.get("start")), _iso(node.get("end"))
        if low and high:
            spans.append((low, high))
        for child in node.values():
            _collect(child, spans, singles)
    elif isinstance(node, list):
        for child in node:
            _collect(child, spans, singles)
    elif (day := _iso(node)) is not None:
        singles.add(day)


def _windows(presented: dict[str, Any]) -> tuple[list[tuple[date, date]], set[date]]:
    """The result's date spans (its period, compared periods) and single dates (its anchor
    date, data bounds and every ISO date in the data, such as a series' period starts)."""
    spans: list[tuple[date, date]] = []
    singles: set[date] = set()
    resolved = presented.get("date_range") or {}
    _collect(resolved, spans, singles)
    low, high = _iso(resolved.get("period_start")), _iso(resolved.get("period_end"))
    if low and high:
        spans.append((low, high))
    if (anchor := _iso(presented.get("anchor_date"))) is not None:
        singles.add(anchor)
    _collect(presented.get("data"), spans, singles)
    return spans, singles


def _fits(day: date, spans: list[tuple[date, date]], singles: set[date]) -> bool:
    return day in singles or any(a <= day <= b for a, b in spans)


Windows = tuple[list[tuple[date, date]], set[date]]


def _match_ok(
    first: tuple[int, int], last: tuple[int, int], year: str | None, windows: Windows
) -> bool:
    """A written date or range ((month, day) to (month, day)) matches the result: every day
    it names lies in the result's period or is one of its dates. Without a year, each year of
    the result is tried."""
    spans, singles = windows
    years = {int(year)} if year else {d.year for span in spans for d in span}
    years |= set() if year else {d.year for d in singles}
    for y in sorted(years):
        try:
            low, high = date(y, *first), date(y, *last)
        except ValueError:
            continue
        if low <= high and _fits(low, spans, singles) and _fits(high, spans, singles):
            return True
    return False


def _fr_month(word: str) -> int:
    key = word.rstrip(".").casefold()
    for name, number in _FR_MONTHS.items():
        if key.startswith(name) or name.startswith(key):
            return number
    raise KeyError(word)


def split_dates(text: str, presented: dict[str, Any], question: str = "") -> tuple[str, list[str]]:
    """The text with every date written in words blanked out (so its day numbers and year are
    not read as amounts), and the dates that do not match the result.

    Scoring version 3: a written date that does not match the result (outside its period and
    not one of its dates, or no such day, like "Feb 30, 2026") always fails as a whole date,
    even when its day numbers happen to appear elsewhere in the result."""
    windows = _windows(presented)
    text = _normal_spaces(text)
    asked = _normal_spaces(question).casefold()
    unmatched: list[str] = []

    def blank(match: re.Match[str], ok: bool) -> str:
        written = match[0].strip()
        # A date the user wrote in the question may be repeated (as ISO dates and amounts).
        if not ok and written.casefold() not in asked:
            unmatched.append(written)
        return " " * len(match[0])

    def en(match: re.Match[str]) -> str:
        m1 = _EN_MONTHS[match["m1"][:3].casefold()]
        m2 = _EN_MONTHS[match["m2"][:3].casefold()] if match["m2"] else m1
        d1 = int(match["d1"])
        d2 = int(match["d2"]) if match["d2"] else d1
        return blank(match, _match_ok((m1, d1), (m2, d2), match["y"], windows))

    def fr(match: re.Match[str]) -> str:
        if match["d3"]:
            m, d = _fr_month(match["m3"]), int(match["d3"])
            return blank(match, _match_ok((m, d), (m, d), match["y3"], windows))
        m2 = _fr_month(match["m2"])
        m1 = _fr_month(match["m1"]) if match["m1"] else m2
        first, last = (m1, int(match["d1"])), (m2, int(match["d2"]))
        return blank(match, _match_ok(first, last, match["y"], windows))

    masked = _FR_DATE.sub(fr, _EN_DATE.sub(en, text))
    return masked, unmatched


def numbers_in(texts: Iterable[str]) -> list[str]:
    return [c for t in texts for c in cores(t)]
