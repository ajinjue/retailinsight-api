"""add_net_sales, add_gross_margin and add_unit_price (PRD 10.8; owner decisions 2026-12-23).

- Net sales: revenue − discount, or revenue when the user says it is already net. The user
  chooses; it is never guessed.
- Gross profit: the base (net sales by default, or revenue) − cost. gross_margin_pct (the
  gross margin, a percentage) is gross_profit / base × 100 on each row; for a group the
  analysis tools divide the totals (app/analytics/ratios.py), never average the row
  percentages.
- Unit price: revenue / quantity, empty when quantity is 0 or when the two have opposite signs.

Discount and cost are read as line totals (the amount for the whole row, as in the demo data),
never per unit. A row with an empty input gets an empty result: nothing is guessed, and the
preview counts it. Values are stored unrounded; display rounds once.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.analytics.ratios import numbers, unit_price_excluded

NET_SALES = "net_sales"
GROSS_PROFIT = "gross_profit"
GROSS_MARGIN_PCT = "gross_margin_pct"
UNIT_PRICE = "unit_price_calc"
NET_OUTPUTS = (NET_SALES,)
MARGIN_OUTPUTS = (GROSS_PROFIT, GROSS_MARGIN_PCT)
PRICE_OUTPUTS = (UNIT_PRICE,)


@dataclass(frozen=True)
class InputCounts:
    """What the inputs hold, for the preview: rows whose result stays empty and why."""

    blank: dict[str, int]  # input column -> rows where it is empty
    below_zero: dict[str, int]  # input column -> rows with a value below zero
    zero_quantity: int = 0
    opposite_signs: int = 0
    larger_than_revenue: int = 0  # discount (or cost) larger than the revenue (or base)
    negative_results: int = 0  # net sales or margins below zero
    empty_results: int = 0  # rows whose first output is empty


def net_sales(revenue: pd.Series, discount: pd.Series | None) -> pd.Series:
    sales = numbers(revenue)
    if discount is None:
        return sales
    return sales - numbers(discount)


def gross_profit(base: pd.Series, cost: pd.Series) -> tuple[pd.Series, pd.Series]:
    """(gross_profit, gross_margin_pct); the percentage is empty where the base is not above
    zero."""
    amount = numbers(base)
    margin = amount - numbers(cost)
    pct = (margin * 100 / amount).where(amount > 0)
    return margin, pct


def unit_price(revenue: pd.Series, quantity: pd.Series) -> pd.Series:
    sales, units = numbers(revenue), numbers(quantity)
    left_out = unit_price_excluded(sales, units)
    price = sales / units.where(units != 0)
    return price.where(~left_out)


def input_counts(
    inputs: dict[str, pd.Series],
    result: pd.Series,
    *,
    compare: tuple[str, str] | None = None,
    quantity: tuple[str, str] | None = None,
) -> InputCounts:
    """inputs: column name -> values. compare: (part, whole) counted when part > whole (a
    discount above the revenue, a cost above the base). quantity: (revenue, quantity) for the
    unit price's left-out rows."""
    values = {name: numbers(v) for name, v in inputs.items()}
    blank = {name: int(v.isna().sum()) for name, v in values.items()}
    below = {name: int((v < 0).sum()) for name, v in values.items()}
    larger = 0
    if compare is not None:
        part, whole = values[compare[0]], values[compare[1]]
        larger = int((part > whole).sum())
    zero = opposite = 0
    if quantity is not None:
        sales, units = values[quantity[0]], values[quantity[1]]
        zero = int((units == 0).sum())
        opposite = int((unit_price_excluded(sales, units) & (units != 0)).sum())
    return InputCounts(
        blank=blank,
        below_zero=below,
        zero_quantity=zero,
        opposite_signs=opposite,
        larger_than_revenue=larger,
        negative_results=int((result < 0).sum()),
        empty_results=int(result.isna().sum()),
    )
