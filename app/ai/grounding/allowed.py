"""What a result allows an answer to say: display values, labels, dates and structure."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.ai.context import COLUMN_KEYS, LLM_RESULT_ROWS, readable_name
from app.ai.grounding.numbers import _display_number, _has, _Number
from app.ai.grounding.text import _ISO_DATE
from app.presentation.format import DASH, hidden_values
from app.schemas.analysis import PresentedResult

# A product-style code: 1-4 ASCII letters, an optional - or _, then 2-12 digits ("P1060",
# "SKU-0042"). It passes only exactly as a shown label or row value (_mask_tokens).
_CODE = re.compile(r"(?P<prefix>[A-Za-z]{1,4})[-_]?\d{2,12}")

# "close to zero" for a correlation coefficient. Threshold: |r| < 0.10 as shown (2 decimals),
# the conventional bound of a negligible correlation; 0.10 and above fail.
NEAR_ZERO_BELOW = Decimal("0.10")


@dataclass
class _Allowed:
    numbers: set[_Number] = field(default_factory=set)
    phrases: list[str] = field(default_factory=list)
    dates: set[date] = field(default_factory=set)
    months: set[tuple[int, int]] = field(default_factory=set)
    structural: set[int] = field(default_factory=set)
    max_rank: int = 0
    # The three counts allowed only in their own wording (_counts); None when not applicable.
    top_bottom: bool = False
    rest: int | None = None  # top_bottom_n: groups not shown
    after_first: int | None = None  # top_bottom_n: rows shown after the first
    whole_months: int | None = None  # calendar months of a whole-month period
    count_nouns: frozenset[str] = frozenset()  # what a count may count (_COUNT_NOUNS)
    # TD-058: exact codes and ISO dates shown in the result (_mask_tokens), whether "close to
    # zero" describes the shown correlation, and what "the two ..." may name (_wordings).
    tokens: set[str] = field(default_factory=set)
    near_zero: bool = False
    coefficient: str | None = None  # the shown coefficient ("0.09", "0,09", "-0.05")
    pairs: frozenset[str] = frozenset()  # "columns" (correlation_check), "periods" (compare)

    @property
    def years(self) -> set[int]:
        return {year for year, _ in self.months}


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _raw_dates(value: Any) -> Iterator[date]:
    if isinstance(value, date | datetime):
        yield value.date() if isinstance(value, datetime) else value
    elif isinstance(value, str):
        found = _ISO_DATE.match(value)
        if found:
            try:
                yield date(int(found[1]), int(found[2]), int(found[3]))
            except ValueError:
                return
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _raw_dates(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _raw_dates(item)


def _months_between(start: date, end: date) -> Iterator[tuple[int, int]]:
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        yield year, month
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _add_range(allowed: _Allowed, start: date | None, end: date | None) -> None:
    if start is None or end is None:
        return
    allowed.dates.update({start, end})
    allowed.months.update(_months_between(min(start, end), max(start, end)))


def _ints(text: str, locale: str) -> Iterable[int]:
    number = _display_number(text, locale)
    if number is not None and number.value == number.value.to_integral_value():
        yield int(number.value)


def _trusted(allowed: _Allowed, text: str, locale: str) -> None:
    """A string the presentation layer formatted from a number or date: any type allowed."""
    number = _display_number(text, locale)
    if number is not None:
        allowed.numbers.add(number)
        if number.value == 0:
            allowed.structural.add(0)  # "zero duplicate rows" when 0 is shown
    elif _has(text, str.isdigit) and _has(text, str.isalpha):
        allowed.phrases.append(text)


def _label(allowed: _Allowed, text: str, locale: str) -> None:
    """Text from the data or the model (category keys, column names, filter values).

    It may be repeated verbatim, and a label that is a plain number ("1001") allows that
    plain number, but it never allows a currency amount, a percentage or a date: a category
    named "$1,250,000.00" or "2019-01-01 promo" must not ground an invented total or month.
    """
    if _CODE.fullmatch(text):
        allowed.tokens.add(text)  # a code-shaped label: masked only in safe context (TD-058)
    elif _has(text, str.isdigit) and _has(text, str.isalpha):
        allowed.phrases.append(text)
    number = _display_number(text, locale)
    if number is not None:
        allowed.numbers.add(_Number(number.value, "plain", False))


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float | Decimal) and not isinstance(value, bool)


def _shown(allowed: _Allowed, raw: Any, shown: str, locale: str) -> None:
    """A display string and the raw value it came from: trusted only if formatted from a
    number, or from a date (an ISO value shown as a medium date)."""
    if _is_number(raw):
        _trusted(allowed, shown, locale)
    elif isinstance(raw, str) and _ISO_DATE.match(raw) and shown != raw:
        _trusted(allowed, shown, locale)
        allowed.dates.update(_raw_dates(raw))
        for day in _raw_dates(raw):
            _add_range(allowed, day, day)
    elif shown != DASH:
        _label(allowed, shown, locale)


def _atoms(allowed: _Allowed, raw: Any, cell: str) -> None:
    """Codes and ISO dates that are a whole value of a shown cell (the cell itself, or one
    element of a list cell such as duplicate_report's example values) and appear verbatim in
    the cell the model saw (TD-058). A code or date inside a longer label gives nothing."""
    values = raw if isinstance(raw, list) else [raw]
    # The elements the cell shows (format.py joins a list with ", "): an exact element, never
    # a substring, so a value cut from the cell gives nothing (security review L3).
    shown = set(cell.split(", "))
    for value in values:
        if isinstance(value, str) and value in shown and (_CODE.fullmatch(value) or _iso(value)):
            allowed.tokens.add(value)


def _iso(text: str) -> bool:
    """A valid calendar date written exactly YYYY-MM-DD."""
    if not _ISO_DATE.fullmatch(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _raw_at(data: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(data, Mapping):
            return None
        data = data.get(part)
    return data


def _raw_rows(data: Any) -> list[Any]:
    """The data rows the display table was built from (format.py's table order)."""
    if isinstance(data, Mapping):
        for name in ("rows", "flagged", "columns", "examples"):
            rows = data.get(name)
            if isinstance(rows, list) and all(isinstance(r, Mapping) for r in rows):
                return rows
    return []


def _allow_display(allowed: _Allowed, result: PresentedResult) -> None:
    """Display values and table cells, trusted by the raw value they were formatted from."""
    display = result.display
    locale = display.locale
    hidden = hidden_values(result.tool_name, result.data)  # never shown to the model
    for path, shown in display.values.items():
        if path not in hidden:
            _shown(allowed, _raw_at(result.data, path), shown, locale)
    if display.table is None:
        return
    rows = _raw_rows(result.data)
    for i, cells in enumerate(display.table.rows[:LLM_RESULT_ROWS]):
        raw_row = rows[i] if i < len(rows) else {}
        for column, cell in zip(display.table.columns, cells, strict=True):
            _shown(allowed, raw_row.get(column), cell, locale)
            _atoms(allowed, raw_row.get(column), cell)
    for column in display.table.columns:
        _label(allowed, column, locale)


def _allow_values(allowed: _Allowed, result: PresentedResult, payload: Mapping[str, Any]) -> None:
    """Display numbers and dates (trusted by where they came from), and labels."""
    locale = result.display.locale
    _allow_display(allowed, result)
    # Strings the explanation payload formats itself (counts, periods, the anchor date).
    table = payload.get("table") or {}
    own = [payload.get("rows_used"), payload.get("period"), payload.get("anchor_date")]
    own += [payload.get("rows_used_asked_period"), payload.get("rows_used_comparison_period")]
    own.append(payload.get("comparison_period"))
    own += [table.get("rows_shown"), table.get("rows_in_result")]
    for warning in payload.get("warnings", []):
        own += [warning.get("count"), warning.get("period")]
        if warning.get("column"):
            _label(allowed, str(warning["column"]), locale)
        for reason, count in (warning.get("reasons") or {}).items():
            own.append(count)
            _label(allowed, str(reason), locale)
    for text in own:
        if isinstance(text, str):
            _trusted(allowed, text, locale)
    for value in (payload.get("grouping") or {}).values():
        if isinstance(value, str):
            _label(allowed, value, locale)
    # Column names, raw ("sales_amount", as in the API result) and readable ("sales amount",
    # as the explanation call saw them).
    names = [v for k, v in (result.grouping or {}).items() if k in COLUMN_KEYS]
    names += [result.metric.column] if result.metric else []
    for name in names:
        if isinstance(name, str):
            _column(allowed, name, locale)
    _allow_filters(allowed, result)


def _column(allowed: _Allowed, name: str, locale: str) -> None:
    _label(allowed, name, locale)
    if readable_name(name) != name:
        _label(allowed, readable_name(name), locale)


def _allow_filters(allowed: _Allowed, result: PresentedResult) -> None:
    """Filter columns and values the routing call chose: labels, or plain numbers."""
    locale = result.display.locale
    for f in result.filters:
        _column(allowed, f.column, locale)
        for v in f.value if isinstance(f.value, list) else [f.value]:
            if _is_number(v):
                allowed.numbers.add(_Number(Decimal(str(v)), "plain", False))
            elif isinstance(v, str):
                _label(allowed, v, locale)


def _allow_dates(allowed: _Allowed, result: PresentedResult) -> None:
    """Dates the result shows, and the months its periods cover (the data's full coverage is
    not shown to the explanation call, so it allows nothing)."""
    resolved = result.date_range
    if resolved is not None:
        _add_range(allowed, resolved.start, resolved.end)
        _add_range(allowed, resolved.period_start, resolved.period_end)
        allowed.dates.add(resolved.anchor_date)
    for warning in result.warnings:
        _add_range(allowed, warning.start, warning.end)
    if resolved is not None and not resolved.empty:
        # The dates the result covers (clipped to the data), not the period asked for.
        allowed.whole_months = _whole_months(resolved.start, resolved.end)
    period_b = (result.grouping or {}).get("period_b")
    if isinstance(period_b, Mapping):
        _add_range(allowed, *(next(_raw_dates(period_b.get(k)), None) for k in ("start", "end")))
    # Dates inside the data (period keys, date metrics) are allowed by _allow_values, and
    # only when they were shown as dates: a text value that starts with a date is a label.


def _whole_months(start: date, end: date) -> int | None:
    """The calendar months from start to end when both ends are whole months, else None."""
    if start.day != 1 or start > end or (end + timedelta(days=1)).day != 1:
        return None
    return (end.year - start.year) * 12 + end.month - start.month + 1


def _preset_days(result: PresentedResult) -> list[int]:
    resolved = result.date_range
    if resolved is None or resolved.preset not in ("last_7_days", "last_30_days", "last_n_days"):
        return []
    return [(resolved.period_end - resolved.period_start).days + 1]


def _allow_structure(
    allowed: _Allowed, result: PresentedResult, payload: Mapping[str, Any]
) -> None:
    """Row and group counts, n, the two periods, filters and preset lengths (number words,
    ranks and small counts may describe them)."""
    locale = result.display.locale
    table = payload.get("table") or {}
    sizes = [
        n
        for key in ("rows_shown", "rows_in_result")
        for n in _ints(str(table.get(key, "")), locale)
    ]
    for key in ("groups", "values_checked", "rows", "columns_with_missing"):
        sizes.extend(_ints(str(payload["values"].get(key, "")), locale))
    n = (result.grouping or {}).get("n")
    if isinstance(n, int):
        sizes.append(n)
    allowed.max_rank = max([*sizes, 0])
    allowed.structural.update(
        sizes, _preset_days(result), [len(result.filters)] if result.filters else []
    )
    if any(w.code == "zero_base" for w in result.warnings):
        allowed.structural.add(0)  # "a base of zero"
    if result.tool_name == "compare_periods":
        allowed.structural.add(2)
        allowed.pairs = frozenset({"periods"})
    if result.tool_name == "correlation_check":
        grouping = result.grouping or {}
        if grouping.get("x") and grouping.get("y") and grouping["x"] != grouping["y"]:
            allowed.pairs = frozenset({"columns"})
        shown_coefficient = str(payload["values"].get("coefficient", DASH))
        coefficient = _display_number(shown_coefficient, locale)
        allowed.near_zero = coefficient is not None and abs(coefficient.value) < NEAR_ZERO_BELOW
        allowed.coefficient = shown_coefficient if coefficient is not None else None
    if result.tool_name == "top_bottom_n":
        shown = next(iter(_ints(str(table.get("rows_shown", "")), locale)), 0)
        groups = next(iter(_ints(str(payload["values"].get("groups", "")), locale)), 0)
        allowed.top_bottom = True
        allowed.count_nouns = _COUNT_NOUNS | _dimension_nouns(result)
        allowed.after_first = shown - 1 if shown >= 2 else None
        allowed.rest = groups - shown if shown and groups > shown else None
    allowed.numbers.update(_Number(Decimal(v), "plain", False) for v in allowed.structural)


def _dimension_nouns(result: PresentedResult) -> frozenset[str]:
    """The grouping dimension's words and their plurals ("store_location": "store",
    "stores", "location", "locations"), so "the next 3 store locations" counts."""
    dimension = (result.grouping or {}).get("dimension")
    words: set[str] = set()
    for word in re.findall(r"[^\W\d_]{2,30}", str(dimension or "").casefold())[:4]:
        words.update({word, word + "s", word + "es"})
        if word.endswith("y"):
            words.add(word[:-1] + "ies")
    return frozenset(words)


def _allowed(result: PresentedResult, payload: Mapping[str, Any]) -> _Allowed:
    allowed = _Allowed()
    _allow_values(allowed, result, payload)
    _allow_dates(allowed, result)
    _allow_structure(allowed, result, payload)
    return allowed


# What a count may count (an allow-list, never a deny-list: "three-quarters", "3 years" or
# "2 bucks" must not pass). The grouping dimension's own words are added per result.
_COUNT_NOUNS = frozenset(
    {
        "category", "categories", "product", "products", "store", "stores", "item", "items",
        "group", "groups", "row", "rows", "one", "ones", "location", "locations", "brand",
        "brands", "region", "regions", "channel", "channels", "customer", "customers",
        "supplier", "suppliers", "catégorie", "catégories", "produit", "produits", "magasin",
        "magasins", "article", "articles", "groupe", "groupes", "ligne", "lignes", "marque",
        "marques", "région", "régions", "canal", "canaux", "emplacement", "emplacements",
        "client", "clients", "fournisseur", "fournisseurs",
    }
)  # fmt: skip
