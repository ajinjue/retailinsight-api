"""The money and band enrichment steps (PRD 10.8; owner decisions 2026-12-23): what each
needs, the derivation it records, its values and the preview counts.

A derivation of these steps holds, besides operation, output and formula:
- source: the revenue column (the value column for bands): steps are grouped by it;
- inputs: input name -> column (revenue, discount, base, cost, quantity, value), so a refresh
  re-reads the same columns and an answer can say why a row has no value;
- roles: column -> the role it was read for (a later role change makes the column stale);
- definition (net sales), basis (margin), method and limits (bands), ratio (gross_margin_pct and
  unit_price_calc, see app/analytics/ratios.py).
A gross_margin_pct numerator names the gross profit's stored column, known only once the
column names are chosen: it is written as OUTPUT_MARK + output and resolved by the registry.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from app.analytics.params import effective_role
from app.preparation.enrich import bands, money
from app.preparation.enrich.texts import count, counted, text
from app.presentation.format import band_label, format_limit
from app.schemas.datasets import DatasetColumn
from app.schemas.preparation import (
    AddGrossMargin,
    AddNetSales,
    AddUnitPrice,
    AddValueBands,
    BandCounts,
    BandRows,
    Blocked,
    BlockedReason,
    InputCount,
    MoneyCounts,
)

OUTPUT_MARK = "@output:"
NUMBER_TYPES = frozenset({"integer", "decimal"})
# Roles whose values are amounts of money: their band limits are shown in the currency.
MONEY_ROLES = frozenset({"revenue", "net_revenue", "unit_price", "discount", "cost", "profit"})
MoneyStep = AddNetSales | AddGrossMargin | AddUnitPrice
MeasureStep = MoneyStep | AddValueBands


@dataclass
class Values:
    """One step's values by output, and the derivation of each output."""

    columns: dict[str, pd.Series]
    derivations: dict[str, dict[str, Any]]


def _blocked(reason: BlockedReason, locale: str, **fields: str) -> Blocked:
    return Blocked(reason=reason, message=text(reason, locale, **fields))


def _role(columns: Sequence[DatasetColumn], name: str | None) -> str | None:
    for c in columns:
        if c.column_name == name:
            return effective_role(c)
    return None


def _type(columns: Sequence[DatasetColumn], name: str) -> str | None:
    return next((c.inferred_type for c in columns if c.column_name == name), None)


def net_sales_column(
    source: str,
    columns: Sequence[DatasetColumn],
    added: Mapping[str, Mapping[str, Any]],
) -> str | None:
    """The net sales column made from source: by a step of the same request (added: stored
    name -> derivation), else by an earlier version."""
    for name, derivation in added.items():
        if derivation.get("operation") == "add_net_sales" and derivation.get("source") == source:
            return name
    for c in columns:
        d = c.derivation or {}
        if c.is_derived and d.get("operation") == "add_net_sales" and d.get("source") == source:
            # Stale net sales (an input changed role) must be rebuilt before a margin uses it.
            return c.column_name if source_change(d, columns) is None else None
    return None


def read_columns(derivation: Mapping[str, Any] | None) -> list[str]:
    """The columns a money or band column was read from (its inputs and ratio sides)."""
    found: list[str] = []
    inputs = (derivation or {}).get("inputs")
    if isinstance(inputs, Mapping):
        found += [str(v) for v in inputs.values()]
    ratio = (derivation or {}).get("ratio")
    if isinstance(ratio, Mapping):
        found += [str(ratio.get("numerator", "")), str(ratio.get("denominator", ""))]
    return [n for n in dict.fromkeys(found) if n]


# ----- problems -----


def problem(
    step: MeasureStep,
    columns: Sequence[DatasetColumn],
    frame: pd.DataFrame,
    added: Mapping[str, Mapping[str, Any]],
    locale: str,
) -> Blocked | None:
    """Why the step cannot run (None: it can). A missing net sales definition is not a
    problem here: a suggestion leaves it for the user (see missing_choice)."""
    if isinstance(step, AddValueBands):
        return _bands_problem(step, columns, frame, locale)
    if _role(columns, step.column) != "revenue":
        return _blocked("no_revenue_column", locale)
    reason: BlockedReason | None = None
    if isinstance(step, AddNetSales):
        reason = _net_sales_problem(step, columns)
    elif isinstance(step, AddUnitPrice):
        if _role(columns, step.quantity_column) != "quantity":
            reason = "no_quantity_column"
    elif _role(columns, step.cost_column) != "cost":
        reason = "no_cost_column"
    elif step.basis == "net_sales" and net_sales_column(step.column, columns, added) is None:
        reason = "no_net_sales"
    return _blocked(reason, locale) if reason is not None else None


def _net_sales_problem(step: AddNetSales, columns: Sequence[DatasetColumn]) -> BlockedReason | None:
    """Subtracting needs a confirmed discount column; with no definition chosen yet, only a
    discount column that is named but not one."""
    if step.definition == "already_net":
        return None
    if step.discount_column is None:
        return "no_discount_column" if step.definition is not None else None
    if _role(columns, step.discount_column) != "discount":
        return "no_discount_column"
    return None


def _bands_problem(
    step: AddValueBands, columns: Sequence[DatasetColumn], frame: pd.DataFrame, locale: str
) -> Blocked | None:
    role = _role(columns, step.column)
    if _type(columns, step.column) not in NUMBER_TYPES or role in ("identifier", "date"):
        return _blocked("not_a_number_column", locale)
    if step.limits is None and bands.equal_limits(frame[step.column]) is None:
        return _blocked("too_few_values", locale, column=step.column)
    return None


def missing_choice(step: MeasureStep, locale: str) -> str | None:
    """The 422 message when the user has not made the step's choice yet."""
    if isinstance(step, AddNetSales) and step.definition is None:
        return text("choose_definition", locale)
    return None


# ----- parameters (what a derivation records besides its values) -----


def params(
    step: MeasureStep,
    columns: Sequence[DatasetColumn],
    frame: pd.DataFrame,
    added: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    if isinstance(step, AddNetSales):
        inputs = {"revenue": step.column}
        roles = {step.column: "revenue"}
        if step.definition == "subtract_discount" and step.discount_column is not None:
            inputs["discount"] = step.discount_column
            roles[step.discount_column] = "discount"
        return {
            "source": step.column,
            "definition": step.definition,
            "inputs": inputs,
            "roles": roles,
        }
    if isinstance(step, AddGrossMargin):
        base = (
            net_sales_column(step.column, columns, added)
            if step.basis == "net_sales"
            else step.column
        )
        return {
            "source": step.column,
            "basis": step.basis,
            "inputs": {"base": base, "cost": step.cost_column},
            "roles": {step.column: "revenue", step.cost_column: "cost"},
        }
    if isinstance(step, AddUnitPrice):
        return {
            "source": step.column,
            "inputs": {"revenue": step.column, "quantity": step.quantity_column},
            "roles": {step.column: "revenue", step.quantity_column: "quantity"},
        }
    limits = step.limits
    if limits is None:
        found = bands.equal_limits(frame[step.column])
        limits = [found.low, found.high] if found is not None else []
    return {
        "source": step.column,
        "method": "own" if step.limits is not None else "equal",
        "limits": [float(v) for v in limits],
        "inputs": {"value": step.column},
        "money": _role(columns, step.column) in MONEY_ROLES,
    }


# ----- values -----


def _derivation(
    operation: str, output: str, recorded: Mapping[str, Any], formula: str, **extra: Any
) -> dict[str, Any]:
    keep = ("source", "definition", "basis", "method", "limits", "money", "inputs", "roles")
    return {
        "operation": operation,
        "output": output,
        **{k: recorded[k] for k in keep if k in recorded},
        "formula": formula,
        **extra,
    }


def derive_net_sales(frame: pd.DataFrame, recorded: Mapping[str, Any]) -> Values:
    inputs = recorded["inputs"]
    revenue, discount = inputs["revenue"], inputs.get("discount")
    subtract = recorded.get("definition") == "subtract_discount" and discount is not None
    values = money.net_sales(frame[revenue], frame[discount] if subtract else None)
    formula = (
        f"{revenue} - {discount} (discount as a line total)"
        if subtract
        else f"{revenue} (already net of discounts)"
    )
    output = money.NET_SALES
    return Values(
        {output: values}, {output: _derivation("add_net_sales", output, recorded, formula)}
    )


def derive_gross_margin(frame: pd.DataFrame, recorded: Mapping[str, Any]) -> Values:
    base, cost = recorded["inputs"]["base"], recorded["inputs"]["cost"]
    margin, pct = money.gross_profit(frame[base], frame[cost])
    numerator = OUTPUT_MARK + money.GROSS_PROFIT
    return Values(
        {money.GROSS_PROFIT: margin, money.GROSS_MARGIN_PCT: pct},
        {
            money.GROSS_PROFIT: _derivation(
                "add_gross_margin",
                money.GROSS_PROFIT,
                recorded,
                f"{base} - {cost} (cost as a line total)",
            ),
            money.GROSS_MARGIN_PCT: _derivation(
                "add_gross_margin",
                money.GROSS_MARGIN_PCT,
                recorded,
                f"{numerator} / {base} x 100 on each row; for a group, the total of {numerator} "
                f"/ the total of {base} x 100, never an average of row percentages",
                ratio={"numerator": numerator, "denominator": base, "rule": "margin"},
            ),
        },
    )


def derive_unit_price(frame: pd.DataFrame, recorded: Mapping[str, Any]) -> Values:
    revenue, quantity = recorded["inputs"]["revenue"], recorded["inputs"]["quantity"]
    output = money.UNIT_PRICE
    return Values(
        {output: money.unit_price(frame[revenue], frame[quantity])},
        {
            output: _derivation(
                "add_unit_price",
                output,
                recorded,
                f"{revenue} / {quantity}, empty when {quantity} is 0 or the two have opposite "
                f"signs; for a group, the total of {revenue} / the total of {quantity}",
                ratio={"numerator": revenue, "denominator": quantity, "rule": "unit_price"},
            )
        },
    )


def derive_bands(frame: pd.DataFrame, recorded: Mapping[str, Any]) -> Values:
    """Equal-group limits are recomputed from the current values (kept when the values can no
    longer make three groups); the user's own limits are kept."""
    source = str(recorded["source"])
    limits = [float(v) for v in recorded["limits"]]
    method = recorded.get("method")
    if method == "equal":
        found = bands.equal_limits(frame[source])
        if found is not None:
            limits = [found.low, found.high]
    a, b = limits
    labels = bands.bands(frame[source], bands.Limits(a, b))
    how = "three equal-sized groups" if method == "equal" else "limits set by the user"
    formula = (
        f"Low: {source} up to and including {a:g}; Medium: above {a:g} up to and including "
        f"{b:g}; High: above {b:g} ({how})"
    )
    derivation = _derivation(
        "add_value_bands", bands.OUTPUT, {**recorded, "limits": limits}, formula
    )
    return Values({bands.OUTPUT: labels}, {bands.OUTPUT: derivation})


def derive(operation: str, frame: pd.DataFrame, recorded: Mapping[str, Any]) -> Values:
    if operation == "add_net_sales":
        return derive_net_sales(frame, recorded)
    if operation == "add_gross_margin":
        return derive_gross_margin(frame, recorded)
    if operation == "add_unit_price":
        return derive_unit_price(frame, recorded)
    return derive_bands(frame, recorded)


def resolve_outputs(derivation: dict[str, Any], names: Mapping[str, str]) -> dict[str, Any]:
    """The derivation with its ratio numerator (when it is exactly OUTPUT_MARK + output) and its
    formula text naming the output's stored name. Nothing else is rewritten: a column of the
    file whose name contains the mark keeps its name in source, inputs and ratio (security
    review of feat/enrich-money, L1)."""
    marks = {OUTPUT_MARK + output: name for output, name in names.items()}
    resolved = dict(derivation)
    formula = resolved.get("formula")
    if isinstance(formula, str):
        for mark, name in marks.items():
            formula = formula.replace(mark, name)
        resolved["formula"] = formula
    ratio = resolved.get("ratio")
    if isinstance(ratio, dict) and ratio.get("numerator") in marks:
        resolved["ratio"] = {**ratio, "numerator": marks[ratio["numerator"]]}
    return resolved


# ----- preview counts -----


def _sentences(
    found: money.InputCounts, operation: str, output: str, base: str, locale: str
) -> list[str]:
    notes = []
    for column, n in found.blank.items():
        if n:
            notes.append(
                counted("count.blank", n, locale, n=count(n, locale), column=column, output=output)
            )
    for column, n in found.below_zero.items():
        if n:
            notes.append(counted("count.below_zero", n, locale, n=count(n, locale), column=column))
    keyed: list[tuple[str, int]] = [
        ("count.zero_quantity", found.zero_quantity),
        ("count.opposite_signs", found.opposite_signs),
        (
            "count.larger_discount" if operation == "add_net_sales" else "count.larger_cost",
            found.larger_than_revenue,
        ),
    ]
    if operation in ("add_net_sales", "add_gross_margin"):
        negative = "count.negative_net" if operation == "add_net_sales" else "count.negative_margin"
        keyed.append((negative, found.negative_results))
    for key, n in keyed:
        if n:
            notes.append(counted(key, n, locale, n=count(n, locale), base=base))
    return notes


def money_counts(
    step: MoneyStep, frame: pd.DataFrame, values: Values, recorded: Mapping[str, Any], locale: str
) -> MoneyCounts:
    inputs: dict[str, str] = dict(recorded["inputs"])
    used = {role: frame[column] for role, column in inputs.items()}
    by_column = {inputs[role]: series for role, series in used.items()}
    first = next(iter(values.columns.values()))
    assumption = None
    if isinstance(step, AddNetSales):
        output = money.NET_SALES
        discount = inputs.get("discount")
        compare = (discount, inputs["revenue"]) if discount else None
        key = "formula.subtract_discount" if discount else "formula.already_net"
        formula = text(key, locale, revenue=inputs["revenue"], discount=discount or "")
        if discount:
            assumption = text("assumption.discount", locale, column=discount)
        found = money.input_counts(by_column, first, compare=compare)
    elif isinstance(step, AddGrossMargin):
        output = money.GROSS_PROFIT
        base, cost = inputs["base"], inputs["cost"]
        on_revenue = recorded.get("basis") == "revenue"
        basis = text("basis.revenue", locale) if on_revenue else ""
        formula = text("formula.margin", locale, base=base, cost=cost, basis=basis)
        assumption = text("assumption.cost", locale, column=cost)
        found = money.input_counts(by_column, first, compare=(cost, base))
    else:
        output = money.UNIT_PRICE
        revenue, quantity = inputs["revenue"], inputs["quantity"]
        formula = text("formula.unit_price", locale, revenue=revenue, quantity=quantity)
        found = money.input_counts(by_column, first, quantity=(revenue, quantity))
    base = inputs.get("base", "")
    notes = _sentences(found, step.operation, output, base, locale)
    discount = inputs.get("discount")
    if discount and found.blank.get(discount):
        notes.append(text("fill_hint", locale, column=discount))
    stored_formula = next(iter(values.derivations.values()))["formula"]
    return MoneyCounts(
        formula=stored_formula,
        formula_display=formula,
        assumption=assumption,
        blank=[InputCount(column=c, rows=n) for c, n in found.blank.items() if n],
        below_zero=[InputCount(column=c, rows=n) for c, n in found.below_zero.items() if n],
        zero_quantity=found.zero_quantity,
        opposite_signs=found.opposite_signs,
        larger_than_base=found.larger_than_revenue,
        negative_results=found.negative_results,
        empty_results=found.empty_results,
        notes=notes,
    )


def band_counts(
    frame: pd.DataFrame, values: Values, locale: str, currency: str | None
) -> BandCounts:
    derivation = values.derivations[bands.OUTPUT]
    source = str(derivation["source"])
    limits = [float(v) for v in derivation["limits"]]
    labels = values.columns[bands.OUTPUT]
    found = bands.band_counts(labels)
    empty = int(frame[source].isna().sum())
    notes = []
    if derivation.get("method") == "equal":
        notes.append(text("bands.equal", locale, column=source))
    if empty:
        notes.append(counted("bands.empty", empty, locale, n=count(empty, locale), column=source))
    return BandCounts(
        method="equal" if derivation.get("method") == "equal" else "own",
        limits=limits,
        limits_display=[format_limit(v, locale, currency) for v in limits],
        bands=[
            BandRows(band=band, label=band_label(band, limits, locale, currency), rows=found[band])  # type: ignore[arg-type]
            for band in bands.BANDS
        ],
        empty_rows=empty,
        notes=notes,
    )


# ----- roles -----


def role_column(columns: Sequence[DatasetColumn], role: str) -> str | None:
    """The first column of the file (not derived) with this role, confirmed or accepted."""
    return next(
        (c.column_name for c in columns if not c.is_derived and effective_role(c) == role), None
    )


def source_change(
    derivation: Mapping[str, Any], columns: Sequence[DatasetColumn]
) -> tuple[str, str] | None:
    """(column, role) of the first input that no longer holds the role it was read for, or
    whose role another column of the file now holds too; None when the inputs are unchanged."""
    roles = derivation.get("roles")
    if not isinstance(roles, Mapping):
        return None
    for column, role in roles.items():
        if _role(columns, str(column)) != role:
            return str(column), str(role)
        if any(
            not c.is_derived and c.column_name != column and effective_role(c) == role
            for c in columns
        ):
            return str(column), str(role)
    return None
