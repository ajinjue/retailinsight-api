"""eval/detectors.py: suspected TD-040, TD-046, TD-049 and TD-051 occurrences (report only)."""

from __future__ import annotations

from eval.detectors import td040, td046, td049, td051

FELL = {"tool_name": "compare_periods", "data": {"change": -100.0}}
ROSE = {"tool_name": "compare_periods", "data": {"change": 100.0}}


def test_td040_direction_against_the_sign() -> None:
    assert td040(["Sales rose 5.2% to $10."], FELL) == ["direction: Sales rose 5.2% to $10."]
    assert td040(["Sales fell 5.2%."], ROSE)
    assert td040(["Sales fell 5.2%."], FELL) == []
    assert td040(["Les ventes sont en hausse."], FELL)


def test_td040_years_as_quantities_and_fraction_words() -> None:
    assert td040(["We sold 2026 units."], {"data": {}})[0].startswith("year as quantity")
    assert td040(["Half of sales came from Ottawa."], {"data": {}})[0].startswith("fraction")
    assert td040(["Sales in 2026 were higher."], {"data": {}}) == []


def test_td046_two_tool_calls_in_one_routing_reply() -> None:
    assert td046([["dataset_overview", "missingness_report"], ["aggregate_metric"]]) == [
        "dataset_overview + missingness_report"
    ]
    assert td046([["aggregate_metric"]]) == []


def test_td049_another_currency_in_a_cad_answer() -> None:
    assert td049(["Sales were $185,445.03 (USD)."])
    assert td049(["Sales were $185,445.03 in US dollars."])
    assert td049(["Ventes : 185 445,03 €."])
    assert td049(["Sales were $185,445.03 (CAD)."]) == []


def test_td051_small_number_beside_a_unit_word() -> None:
    shown = ["$247,513.35", "Jun 1, 2025–Nov 30, 2026"]
    assert td051(["The remaining 3 dollars came from Ottawa."], shown)
    assert td051(["Over the next 2 years."], shown)
    assert td051(["Sales over the last 30 days."], shown, "Sales over the last 30 days") == []
    assert td051(["5 products shown."], shown) == []
