"""Edge-case column names and long text values through the tools (TD-038).

The datasets go through the real upload path, so the column names are the ones a user gets
from an upload with an emoji header or a very long header.
"""

from __future__ import annotations

import pytest

from app.analytics.contract import MAX_TEXT, ToolContext
from tests.analytics.helpers import call, from_csv, sales

EMOJI = "📦 product"
LONG_NAME = "product category as written by the head office merchandising team " * 3
LONG_VALUE = "Hand-thrown stoneware mug, " * 20  # 540 characters, longer than MAX_TEXT

FEB = {"start": "2024-02-01", "end": "2024-02-29"}
JAN = {"start": "2024-01-01", "end": "2024-01-31"}


def _context(header: str, values: tuple[str, str, str]) -> ToolContext:
    a, b, c = (f'"{v}"' for v in values)
    csv = (
        f'day,"{header}",sales\n'
        f"2024-01-30,{a},10\n"
        f"2024-01-31,{b},20\n"
        f"2024-02-01,{a},30\n"
        f"2024-02-02,{c},5\n"
        f"2024-02-03,{b},40\n"
    )
    return from_csv(csv)


def _name(ctx: ToolContext, header: str) -> str:
    """The column name the upload gave the header (it may be cleaned)."""
    for column in ctx.data.columns:
        if column.source_name == header.strip():
            return column.column_name
    raise AssertionError(f"no column for {header!r}")


@pytest.mark.parametrize("header", [EMOJI, LONG_NAME.strip()], ids=["emoji", "long_name"])
def test_group_by_dimension_on_an_edge_name(header: str) -> None:
    ctx = _context(header, ("Mug 🍵", "Tea", "Pot"))
    result = call("group_by_dimension", ctx, metric=sales(), dimension=_name(ctx, header))
    assert [(r["key"], r["value"]) for r in result.data["rows"]] == [
        ("Tea", 60),
        ("Mug 🍵", 40),
        ("Pot", 5),
    ]


@pytest.mark.parametrize("header", [EMOJI, LONG_NAME.strip()], ids=["emoji", "long_name"])
def test_top_bottom_n_on_an_edge_name(header: str) -> None:
    ctx = _context(header, ("Mug 🍵", "Tea", "Pot"))
    result = call("top_bottom_n", ctx, metric=sales(), dimension=_name(ctx, header), n=2)
    assert [(r["rank"], r["key"], r["value"]) for r in result.data["rows"]] == [
        (1, "Tea", 60),
        (2, "Mug 🍵", 40),
    ]


@pytest.mark.parametrize("header", [EMOJI, LONG_NAME.strip()], ids=["emoji", "long_name"])
def test_compare_periods_on_an_edge_name(header: str) -> None:
    ctx = _context(header, ("Mug 🍵", "Tea", "Pot"))
    result = call(
        "compare_periods",
        ctx,
        metric=sales(),
        period_a=FEB,
        period_b=JAN,
        dimension=_name(ctx, header),
    )
    assert (result.data["period_a"]["value"], result.data["period_b"]["value"]) == (75, 30)
    keys = {r["key"] for r in result.data["rows"]}
    assert keys == {"Mug 🍵", "Tea", "Pot"}


def test_a_long_category_is_capped_at_max_text() -> None:
    ctx = _context("product", (LONG_VALUE, "Tea", "Pot"))
    assert len(LONG_VALUE) > MAX_TEXT
    for result in (
        call("group_by_dimension", ctx, metric=sales(), dimension="product"),
        call("top_bottom_n", ctx, metric=sales(), dimension="product", n=3),
    ):
        keys = [r["key"] for r in result.data["rows"]]
        assert LONG_VALUE[:MAX_TEXT] in keys
        assert all(len(k) <= MAX_TEXT for k in keys)
