"""app/presentation/sanitize.py: plain text only, numbers and French spaces untouched."""

from __future__ import annotations

import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.presentation.format import (
    format_count,
    format_currency,
    format_date,
    format_number,
    format_percent,
)
from app.presentation.sanitize import sanitize_list, sanitize_text

NBSP = "\u00a0"
NNBSP = "\u202f"
LOCALES = ["en-CA", "fr-CA", "en-US", "en-GB"]


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("<b>Sales</b> rose", "Sales rose"),
        ("<script>alert(1)</script>Total", "alert(1) Total"),
        ('<img src=x onerror="alert(1)">Total', "Total"),
        ("<scr<script>ipt>alert(1)</script>", "alert(1)"),
        ("&lt;script&gt;alert(1)&lt;/script&gt; ok", "alert(1) ok"),
        ("<!-- hidden --> visible", "visible"),
        ("<a href='javascript:alert(1)'>click</a>", "click"),
        ("unclosed <iframe src=x", "unclosed"),
    ],
)
def test_html_is_removed(payload: str, expected: str) -> None:
    assert sanitize_text(payload) == expected


def test_nested_tags_leave_no_tag_behind() -> None:
    out = sanitize_text("<<script>script>alert(1)<</script>/script>")
    assert "<script" not in out.lower() and "</script" not in out.lower()
    deep = "<" * 10 + "script>" * 10 + "x"
    assert "<script" not in sanitize_text(deep).lower()


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("See [the report](https://evil.example/x) now", "See the report now"),
        ("![tracker](https://evil.example/p.png)Done", "Done"),
        ("[click][1]\n[1]: https://evil.example", "click"),
        ("Visit https://evil.example/path?q=1 today", "Visit today"),
        ("Visit www.evil.example today", "Visit today"),
        ("Go to //evil.example/x", "Go to"),
        ("javascript:alert(1) and data:text/html;base64,AAAA", "and"),
        ("Mail mailto:a@b.example now", "Mail now"),
        ("**Bold** and `code` and ~~gone~~", "Bold and code and gone"),
        ("# Heading\n> quote\n- item", "Heading quote item"),
    ],
)
def test_markdown_and_urls_are_removed(payload: str, expected: str) -> None:
    assert sanitize_text(payload) == expected


@pytest.mark.parametrize(
    "hidden",
    [
        "\u0000",
        "\u0007",
        "\u001b",
        "\u007f",
        "\u200b",
        "\u200e",
        "\u202e",
        "\u2066",
        "\ufeff",
        "\u2028",
        "\u2029",
        "\ue000",
        "\u0085",
    ],
)
def test_control_and_hidden_characters_are_stripped(hidden: str) -> None:
    assert sanitize_text(f"Sales{hidden} rose") == "Sales rose"


def test_newlines_and_tabs_become_single_spaces() -> None:
    assert sanitize_text("a\r\n\tb\n\nc") == "a b c"


@pytest.mark.parametrize(
    "text",
    [
        f"Revenue was 1{NBSP}234,50{NBSP}$ in October",
        f"Variation de +25,0{NBSP}% sur 1{NNBSP}234 ventes",
        "Revenue was $1,234.50, up +25.0% (CA$-3.10 vs. -5.2%)",
        "Sales < $500 in 3 of 4 stores; 2 > 1",
        "R&D and AT&T and sales_amount by store_location",
        "5 * 3 items; e.g. 1.5x",
        "Q3 2026: Oct 1–31, 2026",
    ],
)
def test_legitimate_text_and_numbers_are_unchanged(text: str) -> None:
    assert sanitize_text(text) == text


@given(
    value=st.floats(min_value=-1e15, max_value=1e15, allow_nan=False),
    locale=st.sampled_from(LOCALES),
)
def test_every_formatted_number_passes_through_unchanged(value: float, locale: str) -> None:
    for text in (
        format_currency(value, locale, "CAD", signed=True),
        format_number(value, locale, signed=True),
        format_count(round(value), locale),
        format_percent(value / 1e10, locale, signed=True),
    ):
        assert sanitize_text(f"x {text} y") == f"x {text} y"


@pytest.mark.parametrize("locale", LOCALES)
def test_formatted_dates_pass_through_unchanged(locale: str) -> None:
    text = format_date("2026-03-31T14:05:00", locale)
    assert sanitize_text(text) == text


def test_length_is_capped_at_a_word_boundary() -> None:
    out = sanitize_text("word " * 500, max_chars=50)
    assert len(out) <= 51 and out.endswith("…")
    assert "wor…" not in out


def test_lists_drop_empty_items_and_cap_the_count() -> None:
    assert sanitize_list(["<b></b>", "a", " b ", "c", "d"], max_items=3) == ["a", "b", "c"]


@given(st.text())
def test_output_never_contains_tags_or_hidden_characters(text: str) -> None:
    out = sanitize_text(text)
    assert "\n" not in out and "\r" not in out
    assert not any(ch in out for ch in ("\u0000", "\u200b", "\u202e", "\u2028", "\ufeff"))
    lowered = out.lower()
    assert "<script" not in lowered and "javascript:" not in lowered and "http://" not in lowered


@pytest.mark.parametrize("brk", ["\u2028", "\u2029", "\u0085", "\u000b", "\u000c"])
def test_line_breaks_of_any_kind_never_join_numbers(brk: str) -> None:
    assert sanitize_text(f"1{brk}2 and a{brk}b") == "1 2 and a b"


# ----- security review 2026-12-11 (M4, L4) -----


@pytest.mark.parametrize("payload", ["[" * 50_000, "![" * 25_000, "<!--" * 12_500, "[a](" * 12_500])
def test_pathological_markup_is_handled_in_linear_time(payload: str) -> None:
    started = time.perf_counter()
    out = sanitize_text(payload, max_chars=400)
    assert time.perf_counter() - started < 1.0
    assert len(out) <= 401


@pytest.mark.parametrize("selector", ["️", "︀", "\U000e0100", "\U000e0041"])
def test_variation_selectors_and_tag_characters_are_stripped(selector: str) -> None:
    assert sanitize_text(f"Sa{selector}les") == "Sales"


def test_emphasis_marks_do_not_join_numbers() -> None:
    assert sanitize_text("1**2**3") == "1 2 3"
