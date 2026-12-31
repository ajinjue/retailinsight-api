"""Ratings and CSV export of an answer (PUT/DELETE /api/runs/{id}/feedback, GET .../export.csv).

Answers come from the real question flow with a fake Claude (tests/test_conversations_api.py),
so the saved answer, its run and its table are what a user would rate and export.
"""

from __future__ import annotations

import csv
import io
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from app.db.repositories import feedback as feedback_repo
from app.frames import FrameCache
from app.presentation.table_export import shown_table
from app.questions.slots import SlotPool
from app.schemas.analysis import PresentedResult
from tests.conftest import assert_error_shape
from tests.test_analyze_api import TOTAL_SALES, analyze
from tests.test_conversations_api import Qa, QaFactory, draft, routed
from tests.test_conversations_api import build_qa as build_qa  # noqa: F401 - fixture
from tests.test_conversations_api import qa as qa  # noqa: F401 - fixture
from tests.test_datasets_api import CLEAN_CSV

BY_STORE = {"metric": "sales_amount", "agg": "sum", "dimension": "store_location"}
BY_PRODUCT = {"metric": "sales_amount", "agg": "sum", "dimension": "product_name"}  # > 50 rows
SUM = {"metric": "sales_amount", "agg": "sum"}


def answered(
    build_qa: QaFactory, arguments: dict[str, Any], name: str = "group_by_dimension"
) -> tuple[Qa, dict[str, Any]]:
    qa = build_qa([routed(arguments, name), draft("Sales are shown in the table.")])
    response = qa.ask(qa.conversation())
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert body["kind"] == "answer"
    return qa, body


def rate(qa: Qa, run_id: Any, body: Any, user: uuid.UUID | None = None, **kw: Any) -> Any:
    return qa.client.put(
        f"/api/runs/{run_id}/feedback", json=body, headers=qa.api.auth(user or qa.api.owner, **kw)
    )


def export(qa: Qa, run_id: Any, user: uuid.UUID | None = None) -> Any:
    return qa.client.get(
        f"/api/runs/{run_id}/export.csv", headers=qa.api.auth(user or qa.api.owner)
    )


def read_export(content: bytes) -> tuple[list[str], list[list[str]]]:
    """(provenance lines, table rows): one-cell lines, an empty line, then the table."""
    assert content.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    text = content[3:].decode("utf-8")
    assert "\r\n" in text
    rows = list(csv.reader(io.StringIO(text, newline="")))
    blank = rows.index([])
    preface = rows[:blank]
    assert preface and all(len(line) == 1 for line in preface)
    return [line[0] for line in preface], rows[blank + 1 :]


def read_csv(content: bytes) -> list[list[str]]:
    """The table part of an export (headings, then rows)."""
    return read_export(content)[1]


def _saved_answer(qa: Qa, run_id: str) -> dict[str, Any]:
    [message] = [
        m
        for m in qa.db.state.messages
        if m["role"] == "assistant" and str(m["analysis_run_id"]) == run_id
    ]
    answer: dict[str, Any] = message["answer_json"]
    return answer


def _full_slots(qa: Qa) -> None:
    slots = SlotPool(1)
    assert slots.try_acquire()
    qa.client.app.state.export_slots = slots  # type: ignore[attr-defined]


# ----- ratings -----


def test_a_rating_is_saved_replaced_and_removed(build_qa: QaFactory) -> None:
    qa, body = answered(build_qa, BY_STORE)
    run_id = body["analysis_run_id"]
    first = rate(qa, run_id, {"rating": 1})
    assert first.status_code == 200 and first.json() == {"rating": 1, "comment": None}
    second = rate(qa, run_id, {"rating": -1, "comment": "  Missing\u200b the Ottawa store "})
    assert second.json() == {"rating": -1, "comment": "Missing the Ottawa store"}
    key = (uuid.UUID(run_id), qa.api.owner)
    assert qa.db.state.feedback == {key: {"rating": -1, "comment": "Missing the Ottawa store"}}
    cleared = rate(qa, run_id, {"rating": -1})  # no comment: the earlier one is removed
    assert cleared.json() == {"rating": -1, "comment": None}
    removed = qa.client.delete(f"/api/runs/{run_id}/feedback", headers=qa.api.auth(qa.api.owner))
    assert removed.status_code == 204 and qa.db.state.feedback == {}
    again = qa.client.delete(f"/api/runs/{run_id}/feedback", headers=qa.api.auth(qa.api.owner))
    assert again.status_code == 204  # nothing to remove is fine


@pytest.mark.parametrize(
    "body",
    [
        {"rating": 0},
        {"rating": True},
        {"rating": "1"},
        {"rating": 1.0},
        {},
        {"rating": 1, "comment": "x" * 501},
        {"rating": 1, "extra": 1},
    ],
)
def test_an_invalid_rating_is_422(build_qa: QaFactory, body: dict[str, Any]) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    assert_error_shape(rate(qa, answer["analysis_run_id"], body), 422, "invalid_parameters")
    assert qa.db.state.feedback == {}


def test_a_comment_of_500_characters_is_kept(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    response = rate(qa, answer["analysis_run_id"], {"rating": 1, "comment": "\u00e9" * 500})
    assert response.status_code == 200 and response.json()["comment"] == "\u00e9" * 500


def test_a_comment_is_stored_without_hidden_characters(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    # Sent as JSON escapes: a lone surrogate cannot be encoded as UTF-8 by the client.
    body = '{"rating": 1, "comment": "A\\u0000b\\ud800c\\u202ed\\r\\ne\\u200b"}'
    response = qa.client.put(
        f"/api/runs/{answer['analysis_run_id']}/feedback",
        content=body.encode("ascii"),
        headers={**qa.api.auth(qa.api.owner), "Content-Type": "application/json"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["comment"] == "Abcd\ne"


def test_only_the_owner_rates_or_exports_an_answer(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    run_id = answer["analysis_run_id"]
    intruder = qa.api.stranger
    assert_error_shape(rate(qa, run_id, {"rating": 1}, intruder), 404, "not_found")
    removed = qa.client.delete(f"/api/runs/{run_id}/feedback", headers=qa.api.auth(intruder))
    assert_error_shape(removed, 404, "not_found")
    assert_error_shape(export(qa, run_id, intruder), 404, "not_found")
    assert_error_shape(rate(qa, uuid.uuid4(), {"rating": 1}), 404, "not_found")
    assert qa.db.state.feedback == {}


def test_a_run_detached_by_a_conversation_delete_is_404(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    run_id = answer["analysis_run_id"]
    assert rate(qa, run_id, {"rating": 1}).status_code == 200
    deleted = qa.client.delete(
        f"/api/conversations/{answer['conversation_id']}", headers=qa.api.auth(qa.api.owner)
    )
    assert deleted.status_code == 204
    assert qa.db.state.feedback == {}  # deleted with the conversation (migration 007)
    assert_error_shape(rate(qa, run_id, {"rating": 1}), 404, "not_found")
    assert_error_shape(export(qa, run_id), 404, "not_found")


def test_a_run_without_an_answer_is_404(build_qa: QaFactory) -> None:
    # An /analyze run has no conversation (TD-047 rule).
    qa = build_qa()
    run_id = analyze(qa.api, qa.dataset_id, TOTAL_SALES).json()["analysis_run_id"]
    assert_error_shape(rate(qa, run_id, {"rating": 1}), 404, "not_found")
    assert_error_shape(export(qa, run_id), 404, "not_found")


def test_a_guest_rates_their_own_answer_on_the_demo(build_qa: QaFactory) -> None:
    qa = build_qa([routed(BY_STORE, "group_by_dimension"), draft("Sales are in the table.")])
    qa.db.mark_demo(qa.dataset_id)
    guest = uuid.uuid4()
    conversation = qa.conversation(guest, guest=True)
    answer = qa.ask(conversation, user=guest, guest=True).json()
    response = rate(qa, answer["analysis_run_id"], {"rating": 1}, guest, guest=True)
    assert response.status_code == 200


def test_the_rating_body_is_capped_before_parsing(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    path = f"/api/runs/{answer['analysis_run_id']}/feedback"
    big = qa.client.put(
        path,
        content=b'{"rating": 1, "comment": "' + b"x" * 5000 + b'"}',
        headers={**qa.api.auth(qa.api.owner), "Content-Type": "application/json"},
    )
    assert_error_shape(big, 413, "file_too_large")
    anonymous = qa.client.put(path, json={"rating": 1})
    assert_error_shape(anonymous, 401, "unauthorized")


def test_a_rating_caught_in_a_deadlock_is_503(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    qa.db.fail_on[feedback_repo._UPSERT_SQL] = lambda: psycopg.errors.DeadlockDetected("x")
    response = rate(qa, answer["analysis_run_id"], {"rating": 1})
    assert_error_shape(response, 503, "service_unavailable")  # app/db/pool.py maps it
    assert qa.db.state.feedback == {}


def test_a_rating_by_a_purged_account_is_401(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    qa.db.deleted_users.add(qa.api.owner)
    response = rate(qa, answer["analysis_run_id"], {"rating": 1})
    assert_error_shape(response, 401, "unauthorized")
    assert qa.db.state.feedback == {}


def test_a_rating_removal_with_the_database_down_is_503_and_keeps_it(
    build_qa: QaFactory,
) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    run_id = answer["analysis_run_id"]
    assert rate(qa, run_id, {"rating": 1}).status_code == 200
    qa.db.fail_with_operational_error(feedback_repo._HAS_ANSWER_SQL)
    response = qa.client.delete(f"/api/runs/{run_id}/feedback", headers=qa.api.auth(qa.api.owner))
    assert_error_shape(response, 503, "service_unavailable")
    assert qa.db.state.feedback == {
        (uuid.UUID(run_id), qa.api.owner): {"rating": 1, "comment": None}
    }


# ----- export -----


def test_the_export_is_the_table_the_answer_shows(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    response = export(qa, answer["analysis_run_id"])
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    calculated = read_export(response.content)[0][7]  # "Calculated at: <UTC ISO time>Z"
    day = calculated.removeprefix("Calculated at: ")[:10]
    assert response.headers["content-disposition"] == (
        f'attachment; filename="salesinplain-group-by-dimension-{day}.csv"'
    )
    table = answer["result"]["display"]["table"]
    rows = read_csv(response.content)
    assert rows[0][:2] == ["Store location", "Value (CAD)"]
    assert len(rows) - 1 == len(table["rows"]) and len(rows[0]) == len(table["columns"])
    # Raw numbers: the screen's "$12,345.67" is 12345.67 here.
    for raw, display in zip(rows[1:], table["rows"], strict=True):
        assert raw[0] == display[0]  # the same text label
        assert raw[1] == display[1].replace("$", "").replace(",", "")
    assert any("Montr\u00e9al" in r[0] for r in rows[1:])
    shown = str(len(table["rows"]))
    assert response.headers["x-rows-shown"] == response.headers["x-rows-total"] == shown


def test_the_export_starts_with_its_provenance(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    preface, rows = read_export(export(qa, answer["analysis_run_id"]).content)
    result = answer["result"]
    name = qa.db.state.datasets[qa.dataset_id]["name"]
    assert preface[:5] == [
        "SalesInPlain export",
        f"Dataset: {name} (version 1)",
        "Measure: Total of Sales amount",
        "Grouped by: Store location",
        f"Period: {result['date_range']['start']} to {result['date_range']['end']}",
    ]
    assert preface[5:7] == ["Filters: None", f"Rows used: {result['row_count_used']}"]
    assert preface[7].startswith("Calculated at: ") and preface[7].endswith("Z")
    assert rows[0][0] == "Store location"


def test_a_dataset_name_that_could_be_a_formula_is_protected(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    qa.db.state.datasets[qa.dataset_id]["name"] = "Shop,=HYPERLINK(1)"
    content = export(qa, answer["analysis_run_id"]).content
    preface, _ = read_export(content)
    assert preface[1] == "'Dataset: Shop,=HYPERLINK(1) (version 1)"


def test_a_single_number_answer_exports_one_row(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, SUM, "aggregate_metric")
    response = export(qa, answer["analysis_run_id"])
    assert response.status_code == 200, response.text
    preface, rows = read_export(response.content)
    assert preface[2] == "Measure: Total of Sales amount"
    shown = answer["result"]["display"]["kpi"]["value"]
    assert rows == [
        ["Measure", "Value (CAD)"],
        ["Total of Sales amount", shown.replace("$", "").replace(",", "")],
    ]
    assert response.headers["x-rows-shown"] == response.headers["x-rows-total"] == "1"


def test_a_comparison_exports_both_periods_and_the_change(build_qa: QaFactory) -> None:
    arguments = {
        "metric": "sales_amount",
        "agg": "sum",
        "a_start": "2025-06-16",
        "a_end": "2025-06-30",
        "b_start": "2025-06-01",
        "b_end": "2025-06-15",
    }
    qa, answer = answered(build_qa, arguments, "compare_periods")
    preface, rows = read_export(export(qa, answer["analysis_run_id"]).content)
    assert any(
        line.startswith("Periods: 2025-06-16 to 2025-06-30 compared with") for line in preface
    )
    assert rows[0] == [
        "Measure",
        "Current period",
        "Current (CAD)",
        "Previous period",
        "Previous (CAD)",
        "Change (CAD)",
        "Change (%)",
    ]
    assert rows[1][1] == "2025-06-16 to 2025-06-30" and len(rows) == 2


def test_a_clarifying_question_has_nothing_to_export(build_qa: QaFactory) -> None:
    qa = build_qa([routed({"question": "Which period?"}, "ask_clarification")])
    answer = qa.ask(qa.conversation()).json()
    assert answer["kind"] == "clarification"
    response = export(qa, answer["analysis_run_id"])
    assert_error_shape(response, 404, "not_found")
    assert response.json()["error"]["message"] == "This answer has no table to export."


def test_an_empty_result_has_nothing_to_export(build_qa: QaFactory) -> None:
    nowhere = {**BY_STORE, "filters": [{"column": "store_location", "op": "eq", "values": ["X"]}]}
    qa = build_qa([routed(nowhere, "group_by_dimension"), draft("No sales matched.")])
    answer = qa.ask(qa.conversation()).json()
    assert answer["result"]["status"] == "empty"
    response = export(qa, answer["analysis_run_id"])
    assert_error_shape(response, 404, "not_found")
    assert response.json()["error"]["message"] == "This answer has no table to export."


def test_a_guest_exports_their_own_answer_on_the_demo(build_qa: QaFactory) -> None:
    qa = build_qa([routed(BY_STORE, "group_by_dimension"), draft("Sales are in the table.")])
    qa.db.mark_demo(qa.dataset_id)
    guest = uuid.uuid4()
    answer = qa.ask(qa.conversation(guest, guest=True), user=guest, guest=True).json()
    run_id = answer["analysis_run_id"]
    mine = qa.client.get(f"/api/runs/{run_id}/export.csv", headers=qa.api.auth(guest, guest=True))
    assert mine.status_code == 200, mine.text
    assert read_csv(mine.content)[0][0] == "Store location"
    other = uuid.uuid4()  # another guest on the same demo data
    theirs = qa.client.get(f"/api/runs/{run_id}/export.csv", headers=qa.api.auth(other, guest=True))
    assert_error_shape(theirs, 404, "not_found")


def test_a_capped_answer_exports_every_row(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_PRODUCT)
    shown = answer["result"]["display"]["table"]["rows"]
    total = answer["table_rows_total"]
    assert len(shown) == 50 and total > 50
    runs, usage = len(qa.db.state.runs), dict(qa.db.state.usage)
    response = export(qa, answer["analysis_run_id"])
    assert response.status_code == 200, response.text
    rows = read_csv(response.content)[1:]
    saved = shown_table(PresentedResult.model_validate(answer["result"]), raw=True)
    assert saved is not None and len(saved.rows) == 50
    assert len(rows) == total and rows[:50] == saved.rows  # the shown rows, raw, then the rest
    assert rows[0][1] == shown[0][1].replace("$", "").replace(",", "")
    assert response.headers["x-rows-shown"] == "50"
    assert response.headers["x-rows-total"] == str(total)
    # A re-render: no new run, no daily question.
    assert len(qa.db.state.runs) == runs and qa.db.state.usage == usage


def test_a_capped_answer_uses_the_version_it_was_given_from(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_PRODUCT)
    dataset = qa.db.state.datasets[qa.dataset_id]
    newer = uuid.uuid4()
    qa.db.state.versions[newer] = {
        **qa.db.state.versions[dataset["current_version_id"]],
        "id": newer,
        "version_no": 2,
        "parquet_path": "missing.parquet",
    }
    dataset["current_version_id"] = newer
    response = export(qa, answer["analysis_run_id"])
    assert response.status_code == 200, response.text
    assert len(read_csv(response.content)) - 1 == answer["table_rows_total"]


def test_a_capped_answer_with_a_relative_period_re_runs_on_the_day_it_was_asked(
    build_qa: QaFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.ai.orchestrator as orchestrator

    # The data covers Jun 1 to Jul 1, 2025. Asked on Jul 10, 2025: the last 30 days are
    # Jun 11 to Jul 10 (Jun 2 to Jul 1 if counted from the end of the data).
    monkeypatch.setattr(orchestrator, "_utc_now", lambda: datetime(2025, 7, 10, 18, tzinfo=UTC))
    qa, answer = answered(build_qa, {**BY_PRODUCT, "preset": "last_30_days"})
    assert answer["result"]["date_range"]["anchor"] == "today"
    assert answer["result"]["anchor_date"] == "2025-07-10"
    assert answer["result"]["date_range"]["start"] == "2025-06-11"
    assert answer["table_rows_total"] > 50
    # Exported months later: the real last 30 days have no data, but the re-run keeps the
    # answer's own dates (it would otherwise be refused, or be another table).
    monkeypatch.setattr(orchestrator, "_utc_now", lambda: datetime(2025, 10, 1, tzinfo=UTC))
    response = export(qa, answer["analysis_run_id"])
    assert response.status_code == 200, response.text
    assert len(read_csv(response.content)) - 1 == answer["table_rows_total"]


def test_a_today_answer_without_its_day_is_not_re_run(build_qa: QaFactory) -> None:
    # Security review L2: never re-run a "today" answer on the current date. A saved range
    # without its day does not validate, so the answer is refused before any re-run (the
    # export's own check is a second guard).
    qa, answer = answered(build_qa, BY_PRODUCT)
    saved = _saved_answer(qa, answer["analysis_run_id"])
    assert saved["result"]["date_range"]["anchor"] == "today"
    saved["result"]["date_range"]["anchor_date"] = None
    assert_error_shape(export(qa, answer["analysis_run_id"]), 404, "not_found")


def test_a_capped_export_needs_a_version_the_user_may_still_read(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_PRODUCT)
    version = qa.db.state.datasets[qa.dataset_id]["current_version_id"]
    qa.db.state.versions[version]["status"] = "processing"  # no longer ready
    assert_error_shape(export(qa, answer["analysis_run_id"]), 404, "not_found")


def test_a_capped_answer_that_cannot_be_rebuilt_as_shown_is_409(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_PRODUCT)
    saved = _saved_answer(qa, answer["analysis_run_id"])
    saved["result"]["display"]["table"]["rows"][0][1] = "$1.00"  # not what the tool gives
    assert_error_shape(export(qa, answer["analysis_run_id"]), 409, "export_changed")


def test_a_capped_answer_whose_parameters_no_longer_validate_is_409(
    build_qa: QaFactory,
) -> None:
    qa, answer = answered(build_qa, BY_PRODUCT)
    [run] = [r for r in qa.db.state.runs if str(r["id"]) == answer["analysis_run_id"]]
    run["parameters_json"] = {**run["parameters_json"], "dimension": "no_such_column"}
    assert_error_shape(export(qa, answer["analysis_run_id"]), 409, "export_changed")


def test_re_runs_are_limited(build_qa: QaFactory) -> None:
    qa, capped = answered(build_qa, BY_PRODUCT)
    _full_slots(qa)
    busy = export(qa, capped["analysis_run_id"])
    assert_error_shape(busy, 503, "service_unavailable")
    assert busy.json()["error"]["retry_after"] == 5
    assert busy.headers["retry-after"] == "5"  # like the other busy paths (TD-093)


def test_a_storage_failure_during_a_re_run_is_503_and_frees_the_slot(
    build_qa: QaFactory,
) -> None:
    qa, capped = answered(build_qa, BY_PRODUCT)
    slots = SlotPool(1)
    qa.client.app.state.export_slots = slots  # type: ignore[attr-defined]
    qa.client.app.state.frame_cache = FrameCache(3)  # type: ignore[attr-defined]  # read Storage
    qa.api.storage.fail_download = True
    failed = export(qa, capped["analysis_run_id"])
    assert_error_shape(failed, 503, "service_unavailable")
    assert slots.try_acquire()  # the slot was given back
    slots.release()
    qa.api.storage.fail_download = False
    assert export(qa, capped["analysis_run_id"]).status_code == 200


def test_an_uncapped_export_needs_no_re_run_slot(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    _full_slots(qa)
    assert export(qa, answer["analysis_run_id"]).status_code == 200


def test_ratings_and_exports_log_no_user_text(
    build_qa: QaFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    qa, answer = answered(build_qa, BY_PRODUCT)
    run_id = answer["analysis_run_id"]
    secret = "zebra-comment-text"
    rate(qa, run_id, {"rating": 1, "comment": secret})
    rate(qa, run_id, {"rating": 1, "comment": secret * 50})  # 422
    saved = _saved_answer(qa, run_id)
    saved["result"]["display"]["table"]["rows"][0][0] = "zebra-cell-value"
    assert export(qa, run_id).status_code == 409
    assert "zebra" not in caplog.text


def test_an_answer_saved_before_undated_rows_counted_keeps_its_numbers_and_exports_409(
    build_qa: QaFactory,
) -> None:
    """fix/undated-rows: an answer saved while rows without a date were dropped keeps its saved
    numbers; exporting its capped table re-runs the tool, which now includes those rows, so
    the rows differ and the export is refused (409), never a different table."""
    rows = list(csv.reader(io.StringIO(CLEAN_CSV.decode("utf-8"), newline="")))
    for row in rows[1:31]:
        row[1] = ""  # transaction_date
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    undated = out.getvalue()
    qa = build_qa(
        [routed(BY_PRODUCT, "group_by_dimension"), draft("Sales are shown in the table.")]
    )
    qa.dataset_id = qa.api.uploaded(undated.encode())
    response = qa.ask(qa.conversation())
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["kind"] == "answer"
    assert answer["table_rows_total"] > 50
    saved = _saved_answer(qa, answer["analysis_run_id"])
    # As saved before the fix: the first product's total without its undated rows.
    saved["result"]["display"]["table"]["rows"][0][1] = "$0.01"
    before = [list(r) for r in saved["result"]["display"]["table"]["rows"]]
    assert_error_shape(export(qa, answer["analysis_run_id"]), 409, "export_changed")
    assert saved["result"]["display"]["table"]["rows"] == before  # the saved numbers stay
