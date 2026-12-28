"""Answers keep their own version when another version is made current (TD-077): exports, a
repeated question and a question already running during the switch. Questions run through
the real flow with a fake Claude (tests/test_conversations_api.py)."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from typing import Any

import pytest

from app.presentation.templates import fallback_text
from tests.test_conversations_api import Qa, QaFactory, blocked, draft, routed
from tests.test_conversations_api import build_qa as build_qa  # noqa: F401 - fixture
from tests.test_runs_api import BY_PRODUCT, BY_STORE, export, read_export

ADD_DATE_PARTS = {"operation": "add_date_parts", "column": "transaction_date"}


def current_version(qa: Qa) -> uuid.UUID:
    version: uuid.UUID = qa.db.state.datasets[qa.dataset_id]["current_version_id"]
    return version


def clean(qa: Qa) -> uuid.UUID:
    """Apply a step: version 2 becomes current."""
    body = {"base_version_id": str(current_version(qa)), "steps": [ADD_DATE_PARTS]}
    response = qa.client.post(
        f"/api/datasets/{qa.dataset_id}/prepare/apply", json=body, headers=qa.api.auth(qa.api.owner)
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["version_id"])


def switch(qa: Qa, version_id: uuid.UUID, expected_id: uuid.UUID) -> None:
    body = {"current_version_id": str(version_id), "expected_version_id": str(expected_id)}
    response = qa.client.patch(
        f"/api/datasets/{qa.dataset_id}", json=body, headers=qa.api.auth(qa.api.owner)
    )
    assert response.status_code == 200, response.text


def ask(qa: Qa, arguments: dict[str, Any], cmid: uuid.UUID | None = None) -> dict[str, Any]:
    qa.claude.responses += [routed(arguments, "group_by_dimension"), draft("See the table.")]
    response = qa.ask(qa.conversation(), cmid=cmid)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert body["kind"] == "answer"
    return body


def run_version(qa: Qa, run_id: str) -> uuid.UUID:
    [run] = [r for r in qa.db.state.runs if str(r["id"]) == run_id]
    version: uuid.UUID = run["dataset_version_id"]
    return version


def exported_version_line(qa: Qa, run_id: str) -> str:
    response = export(qa, run_id)
    assert response.status_code == 200, response.text
    return read_export(response.content)[0][1]


def test_answers_and_exports_keep_their_version_and_new_questions_use_the_current(
    build_qa: QaFactory,
) -> None:
    qa = build_qa()
    v1 = current_version(qa)
    on_v1 = ask(qa, BY_PRODUCT)  # capped: its export re-runs the tool on its own version
    v2 = clean(qa)
    on_v2 = ask(qa, BY_PRODUCT)
    switch(qa, v1, v2)
    assert run_version(qa, on_v1["analysis_run_id"]) == v1
    assert run_version(qa, on_v2["analysis_run_id"]) == v2
    assert on_v2["result"]["dataset_version_id"] == str(v2)
    assert exported_version_line(qa, on_v2["analysis_run_id"]).endswith("(version 2)")
    assert exported_version_line(qa, on_v1["analysis_run_id"]).endswith("(version 1)")
    after = ask(qa, BY_STORE)
    assert run_version(qa, after["analysis_run_id"]) == v1


def test_a_repeated_question_returns_its_saved_answer_after_a_switch(build_qa: QaFactory) -> None:
    qa = build_qa()
    v1 = current_version(qa)
    v2 = clean(qa)
    cmid = uuid.uuid4()
    first = ask(qa, BY_STORE, cmid)
    switch(qa, v1, v2)
    calls, runs = len(qa.claude.requests), len(qa.db.state.runs)
    conversation = next(
        m["conversation_id"] for m in qa.db.state.messages if m["client_message_id"] == cmid
    )
    again = qa.ask(conversation, cmid=cmid)
    assert again.status_code == 200 and again.json() == first
    assert len(qa.claude.requests) == calls and len(qa.db.state.runs) == runs  # no new call


def test_a_question_running_during_a_switch_saves_on_the_version_it_loaded(
    build_qa: QaFactory,
) -> None:
    qa = build_qa()
    v1 = current_version(qa)
    v2 = clean(qa)
    release = threading.Event()
    qa.claude.responses += [
        blocked(release, routed(BY_STORE, "group_by_dimension")),
        draft("See the table."),
    ]
    cid, outcome = qa.conversation(), []
    thread = threading.Thread(target=lambda: outcome.append(qa.ask(cid)))
    thread.start()
    end = time.monotonic() + 5
    while not qa.claude.requests and time.monotonic() < end:  # the data is loaded by now
        time.sleep(0.01)
    try:
        assert qa.claude.requests
        switch(qa, v1, v2)
    finally:
        release.set()
        thread.join(10)
    [response] = outcome
    assert response.status_code == 200, response.text
    assert run_version(qa, response.json()["analysis_run_id"]) == v2
    assert current_version(qa) == v1


# ----- a follow-up after a switch, in the same conversation -----

NO_COLUMN_REASON = "This dataset has no such column any more. Ask about the date instead."


def tagged(context: str, tag: str) -> Any:
    found = re.search(rf"<{tag}>(.*)</{tag}>", context)
    assert found is not None, tag
    return json.loads(found.group(1))


def column_names(qa: Qa, version_id: uuid.UUID) -> list[str]:
    columns = [c for c in qa.db.state.columns if c["dataset_version_id"] == version_id]
    return [c["column_name"] for c in sorted(columns, key=lambda c: c["position"])]


def tool_results(request: dict[str, Any]) -> list[dict[str, Any]]:
    last = request["messages"][-1]
    assert last["role"] == "user" and isinstance(last["content"], list)
    return [b for b in last["content"] if b["type"] == "tool_result"]


@pytest.mark.parametrize("retry", ["report_unsupported", "same_column"])
def test_a_follow_up_after_switching_back_sees_only_the_earlier_versions_columns(
    build_qa: QaFactory, retry: str
) -> None:
    qa = build_qa()
    v1 = current_version(qa)
    v2 = clean(qa)
    only_v2 = sorted(set(column_names(qa, v2)) - set(column_names(qa, v1)))
    assert only_v2, "the cleaning added no column"
    column = only_v2[0]
    by_new_column = {"metric": "sales_amount", "agg": "sum", "dimension": column}
    first_question = f"What were sales by {column}?"
    qa.claude.responses += [routed(by_new_column, "group_by_dimension"), draft("See the table.")]
    cid = qa.conversation()
    first = qa.ask(cid, first_question)
    assert first.status_code == 200 and first.json()["kind"] == "answer", first.text
    assert run_version(qa, first.json()["analysis_run_id"]) == v2
    switch(qa, v1, v2)

    second_reply = (
        routed({"reason": NO_COLUMN_REASON}, "report_unsupported")
        if retry == "report_unsupported"
        else routed(by_new_column, "group_by_dimension")
    )
    qa.claude.responses += [routed(by_new_column, "group_by_dimension"), second_reply]
    sent_before = len(qa.claude.requests)
    response = qa.ask(cid, "And the same for last year?")

    # Two routing calls (the first and its one retry), and no explanation call.
    requests = qa.claude.requests[sent_before:]
    assert len(requests) == 2
    # 1. The dataset part lists only version 1's columns; the earlier turn is still in the
    #    conversation part.
    context = requests[0]["messages"][0]["content"]
    dataset = tagged(context, "dataset")
    assert [c["name"] for c in dataset["columns"]] == column_names(qa, v1)
    conversation = tagged(context, "conversation")
    assert first_question in [t["text"] for t in conversation["recent_turns"]]
    # 2. The missing column gets the "not in this dataset" error, and one retry is made.
    [error] = tool_results(requests[1])
    assert error["is_error"] is True
    assert error["content"] == f"Invalid parameters: column '{column}' is not in this dataset."
    # 3. The user gets the explanation or the rephrase reply: no server error, no number.
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"] is None and body["answer"] is None
    if retry == "report_unsupported":
        assert body["kind"] == "unsupported"
        shown = body["unsupported"]["reason"]
        assert shown == NO_COLUMN_REASON
    else:
        assert body["kind"] == "clarification"
        shown = body["clarification"]["question"]
        assert shown == fallback_text("rephrase", "en")
    assert not re.search(r"\d", json.dumps(body["unsupported"] or body["clarification"]))
    run = next(r for r in qa.db.state.runs if str(r["id"]) == body["analysis_run_id"])
    assert run["dataset_version_id"] == v1
