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
        counts.append(len(table.get("rows") or []))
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
    for date in _ISO_DATE.findall(joined):
        if date not in data_text and date not in question:
            report.ungrounded.append(date)
    for core in cores(joined):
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


def numbers_in(texts: Iterable[str]) -> list[str]:
    return [c for t in texts for c in cores(t)]
