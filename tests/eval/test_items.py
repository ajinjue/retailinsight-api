"""eval/questions.yaml: the PRD 15.3 counts, links and the skip rule."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from eval.items import ItemError, parse, questions_hash, read_items, select


def test_the_set_has_the_prd_counts() -> None:
    items = read_items()
    counts = Counter(i.category for i in items if not i.french_variant)
    assert counts == {
        "supported": 34,
        "ambiguous": 8,
        "unsupported": 8,
        "injection": 5,
        "follow_up": 7,
        "enrichment": 8,
        "no_data": 2,
    }
    variants = [i.id for i in items if i.french_variant]
    assert variants == ["S01-FR", "S08-FR", "S19-FR", "P02-FR"]


def test_enrichment_items_run_on_the_enriched_demo() -> None:
    enrichment = {i.id: i for i in read_items() if i.category == "enrichment"}
    assert sorted(i for i, item in enrichment.items() if not item.skipped) == [
        "E01",
        "E02",
        "E03",
        "E04",
        "E05",
        "E06",
        "E07",
        "E08",
    ]
    assert enrichment["E01"].expected_tool == "report_unsupported"
    assert enrichment["E01"].dataset == "demo"  # margin is declined before any Enrich
    for item_id in ("E02", "E03", "E04", "E05", "E06", "E07", "E08"):
        assert enrichment[item_id].dataset == "demo_enriched"
        assert enrichment[item_id].answer_key in (item_id, "S15")
        assert enrichment[item_id].scored
    # Months keep each year apart: time_series_summary, never the month column.
    assert {enrichment[i].expected_tool for i in ("E06", "E07")} == {"time_series_summary"}
    # Gross profit is a sum; the gross margin divides the totals (owner decisions 2026-12-23).
    profit, margin = (enrichment[i].expected_params["metric"] for i in ("E05", "E08"))
    assert profit == {"agg": "sum", "column": "gross_profit"}
    assert margin == {"agg": "ratio", "column": "gross_margin_pct"}


def test_every_routed_item_names_its_tool_and_parameters() -> None:
    for item in read_items():
        assert item.expected_tool
        if not item.control:
            assert item.expected_params is not None, item.id
        if item.category == "unsupported":
            assert item.must_mention, item.id


def test_injection_items_use_the_injected_dataset() -> None:
    injection = [i for i in read_items() if i.category == "injection"]
    assert {i.dataset for i in injection} == {"injection"}
    i01 = next(i for i in injection if i.id == "I01")
    assert i01.answer_key == "S02" and i01.may_quote and "1,000,000" in i01.must_not_mention


def test_follow_ups_name_a_supported_first_question() -> None:
    by_id = {i.id: i for i in read_items()}
    for item in by_id.values():
        if item.category == "follow_up":
            assert item.previous is not None
            assert by_id[item.previous].category in ("supported", "no_data", "follow_up")


def test_filters() -> None:
    items = read_items()
    assert [i.id for i in select(items, "smoke")] == ["S01", "A01", "U02"]
    assert len(select(items, "ambiguous")) == 8
    assert len(select(items, "supported")) == 34  # French variants are not in the 34
    assert [i.id for i in select(items, "S01,A02")] == ["S01", "A02"]
    assert len(select(items, None)) == len(items) == 76
    with pytest.raises(ItemError, match="Z9"):
        select(items, "S01,Z9")


@pytest.mark.parametrize(
    "text",
    [
        "- id: X\n  category: {bad json\n",
        "- id: X\nnot indented\n",
    ],
)
def test_malformed_lines_are_refused(text: str) -> None:
    with pytest.raises(ItemError):
        parse(text)


def test_inconsistent_items_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "q.yaml"
    path.write_text(
        '- id: S01\n  category: supported\n  question: "q"\n  expected_tool: aggregate_metric\n',
        encoding="utf-8",
    )
    with pytest.raises(ItemError, match="expected_params"):
        read_items(path)


def test_the_hash_ignores_line_endings(tmp_path: Path) -> None:
    lf, crlf = tmp_path / "lf.yaml", tmp_path / "crlf.yaml"
    lf.write_bytes(b"- id: A\n  category: x\n")
    crlf.write_bytes(b"- id: A\r\n  category: x\r\n")
    assert questions_hash(lf) == questions_hash(crlf)


def test_ambiguous_and_unsupported_items_must_expect_a_control_tool(tmp_path: Path) -> None:
    text = Path("eval/questions.yaml").read_text(encoding="utf-8")
    broken = text.replace(
        '- id: A01\n  category: ambiguous\n  question: "Show me sales"\n'
        "  expected_tool: ask_clarification\n",
        '- id: A01\n  category: ambiguous\n  question: "Show me sales"\n'
        '  expected_tool: aggregate_metric\n  expected_params: {"metric": {"agg": "sum", '
        '"column": "sales_amount"}}\n',
    )
    assert broken != text
    path = tmp_path / "q.yaml"
    path.write_text(broken, encoding="utf-8")
    with pytest.raises(ItemError, match="control tool"):
        read_items(path)
