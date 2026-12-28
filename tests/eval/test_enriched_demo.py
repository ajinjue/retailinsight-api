"""Adding the Enrich columns changes no existing answer (owner decision 2026-12-22): every
active evaluation item's expected tool call gives the same result on the enriched demo as on
the plain demo, except the two tools that describe the columns themselves."""

from __future__ import annotations

import pytest

from app.analytics.registry import run_tool
from eval.items import read_items
from tests.analytics.helpers import dataset
from tests.enrich_helpers import demo_enriched, demo_v1

DESCRIBE_COLUMNS = {"dataset_overview", "missingness_report"}
ITEMS = [
    i
    for i in read_items()
    if i.scored
    and not i.control
    and i.category != "no_data"  # periods without data: the app's reply, no result
    and i.dataset == "demo"
    and i.expected_params is not None
]


@pytest.mark.parametrize("item", ITEMS, ids=[i.id for i in ITEMS])
def test_an_existing_question_gives_the_same_result_on_the_enriched_demo(item) -> None:  # type: ignore[no-untyped-def]
    params = dict(item.expected_params or {})
    plain = run_tool(item.expected_tool, params, dataset(demo_v1().frame, demo_v1().columns))
    enriched = demo_enriched()
    after = run_tool(item.expected_tool, params, dataset(enriched.frame, enriched.columns))
    if item.expected_tool in DESCRIBE_COLUMNS:
        if item.expected_tool == "dataset_overview":
            assert after.data["column_count"] == plain.data["column_count"] + 10
            assert after.data["missing_cells"] == plain.data["missing_cells"]
        else:
            assert after.data["columns"] == plain.data["columns"]
        return
    assert after.data == plain.data, item.id
    assert after.row_count_used == plain.row_count_used
    assert after.grouping == plain.grouping
    assert after.warnings == plain.warnings


def test_the_check_covers_the_existing_items() -> None:
    assert len(ITEMS) == 40  # the 34 supported questions and the 6 follow-ups
