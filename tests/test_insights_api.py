"""Saved insights (POST /api/insights, PATCH and DELETE /api/insights/{id}; FR-21, step 6.2).

Answers come from the real question flow with a fake Claude (tests/test_conversations_api.py),
so an insight is saved from what a user would see. The SQL itself is checked against the
development database in tests/test_db_insights.py.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import psycopg
import pytest

from app.db.repositories import insights as insights_repo
from tests.conftest import assert_error_shape
from tests.test_analyze_api import TOTAL_SALES, analyze
from tests.test_conversations_api import Qa, QaFactory, draft, routed
from tests.test_conversations_api import build_qa as build_qa  # noqa: F401 - fixture
from tests.test_conversations_api import qa as qa  # noqa: F401 - fixture
from tests.test_runs_api import BY_STORE, answered, export

FIELDS = {
    "id",
    "analysis_run_id",
    "conversation_id",
    "dataset_id",
    "title",
    "note",
    "pinned",
    "created_at",
}


def save(qa: Qa, body: Any, user: uuid.UUID | None = None, **kw: Any) -> Any:
    return qa.client.post(
        "/api/insights", json=body, headers=qa.api.auth(user or qa.api.owner, **kw)
    )


def edit(qa: Qa, insight_id: Any, body: Any, user: uuid.UUID | None = None, **kw: Any) -> Any:
    return qa.client.patch(
        f"/api/insights/{insight_id}", json=body, headers=qa.api.auth(user or qa.api.owner, **kw)
    )


def remove(qa: Qa, insight_id: Any, user: uuid.UUID | None = None, **kw: Any) -> Any:
    return qa.client.delete(
        f"/api/insights/{insight_id}", headers=qa.api.auth(user or qa.api.owner, **kw)
    )


def saved(build_qa: QaFactory, **body: Any) -> tuple[Qa, dict[str, Any], dict[str, Any]]:
    qa, answer = answered(build_qa, BY_STORE)
    response = save(qa, {"analysis_run_id": answer["analysis_run_id"], "title": "Stores", **body})
    assert response.status_code == 201, response.text
    insight: dict[str, Any] = response.json()
    return qa, answer, insight


# ----- save -----


def test_an_answer_is_saved_with_its_own_copy_and_dataset(build_qa: QaFactory) -> None:
    qa, answer, insight = saved(build_qa, note="  For the Monday meeting  ")
    assert set(insight) == FIELDS
    assert insight["analysis_run_id"] == answer["analysis_run_id"]
    assert insight["conversation_id"] == answer["conversation_id"]
    assert insight["dataset_id"] == str(qa.dataset_id)  # from the run's version, on the server
    assert (insight["title"], insight["note"], insight["pinned"]) == (
        "Stores",
        "For the Monday meeting",
        False,
    )
    [row] = qa.db.state.insights.values()
    assert row["answer_json"] == answer  # the saved answer, as the message stores it


def test_saving_the_same_answer_again_returns_the_saved_insight(build_qa: QaFactory) -> None:
    qa, answer, insight = saved(build_qa)
    again = save(qa, {"analysis_run_id": answer["analysis_run_id"], "title": "Other title"})
    assert again.status_code == 200
    assert again.json() == insight  # unchanged: the new title is ignored
    assert len(qa.db.state.insights) == 1


def test_the_title_and_note_are_cleaned_and_checked(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    body = {
        "analysis_run_id": answer["analysis_run_id"],
        "title": "  Top​ stores\n\tby  sales ",
        "note": "Line one\r\nline two‮",
    }
    response = save(qa, body)
    assert response.status_code == 201, response.text
    assert response.json()["title"] == "Top stores by sales"
    assert response.json()["note"] == "Line one\nline two"


def test_a_title_of_120_characters_and_a_note_of_1000_are_kept(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    body = {
        "analysis_run_id": answer["analysis_run_id"],
        "title": "é" * 120,
        "note": "\U0001f600" * 1000,
    }
    response = save(qa, body)
    assert response.status_code == 201, response.text
    assert len(response.json()["title"]) == 120 and len(response.json()["note"]) == 1000


@pytest.mark.parametrize(
    "change",
    [
        {"title": ""},
        {"title": " ​ "},
        {"title": "x" * 121},
        {"title": None},
        {"note": "x" * 1001},
        {"extra": 1},
        {"analysis_run_id": "not-a-uuid"},
        # The server alone sets these (TD-047): a client value is refused, never stored.
        {"dataset_id": "00000000-0000-4000-8000-000000000000"},
        {"answer_json": {"kind": "answer"}},
        {"user_id": "00000000-0000-4000-8000-000000000000"},
        {"pinned": True},
    ],
)
def test_an_invalid_save_is_422(build_qa: QaFactory, change: dict[str, Any]) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    body = {"analysis_run_id": answer["analysis_run_id"], "title": "Stores", **change}
    assert_error_shape(save(qa, body), 422, "invalid_parameters")
    assert qa.db.state.insights == {}


def test_a_save_without_a_title_is_422(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    response = save(qa, {"analysis_run_id": answer["analysis_run_id"]})
    assert_error_shape(response, 422, "invalid_parameters")


def test_only_the_owner_saves_an_answer(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    body = {"analysis_run_id": answer["analysis_run_id"], "title": "Stores"}
    assert_error_shape(save(qa, body, qa.api.stranger), 404, "not_found")
    assert_error_shape(save(qa, {**body, "analysis_run_id": str(uuid.uuid4())}), 404, "not_found")
    assert qa.db.state.insights == {}


def test_a_clarifying_question_cannot_be_saved(build_qa: QaFactory) -> None:
    qa = build_qa([routed({"question": "Which period?"}, "ask_clarification")])
    answer = qa.ask(qa.conversation()).json()
    assert answer["kind"] == "clarification"
    response = save(qa, {"analysis_run_id": answer["analysis_run_id"], "title": "Q"})
    assert_error_shape(response, 404, "not_found")
    assert qa.db.state.insights == {}


def test_an_analyze_run_cannot_be_saved(build_qa: QaFactory) -> None:
    qa = build_qa()
    run_id = analyze(qa.api, qa.dataset_id, TOTAL_SALES).json()["analysis_run_id"]
    assert_error_shape(save(qa, {"analysis_run_id": run_id, "title": "T"}), 404, "not_found")


def test_a_run_detached_by_a_conversation_delete_cannot_be_saved(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    deleted = qa.client.delete(
        f"/api/conversations/{answer['conversation_id']}", headers=qa.api.auth(qa.api.owner)
    )
    assert deleted.status_code == 204
    body = {"analysis_run_id": answer["analysis_run_id"], "title": "Stores"}
    assert_error_shape(save(qa, body), 404, "not_found")


def test_a_guest_saves_edits_and_deletes_their_own_insight(build_qa: QaFactory) -> None:
    qa = build_qa([routed(BY_STORE, "group_by_dimension"), draft("Sales are in the table.")])
    qa.db.mark_demo(qa.dataset_id)
    guest = uuid.uuid4()
    answer = qa.ask(qa.conversation(guest, guest=True), user=guest, guest=True).json()
    body = {"analysis_run_id": answer["analysis_run_id"], "title": "Demo stores"}
    created = save(qa, body, guest, guest=True)
    assert created.status_code == 201, created.text
    insight = created.json()
    assert insight["dataset_id"] == str(qa.dataset_id)  # the demo dataset
    other = uuid.uuid4()  # another guest on the same demo data
    assert_error_shape(save(qa, body, other, guest=True), 404, "not_found")
    assert_error_shape(
        edit(qa, insight["id"], {"pinned": True}, other, guest=True), 404, "not_found"
    )
    pinned = edit(qa, insight["id"], {"pinned": True}, guest, guest=True)
    assert pinned.status_code == 200 and pinned.json()["pinned"] is True
    assert remove(qa, insight["id"], guest, guest=True).status_code == 204
    assert qa.db.state.insights == {}


def test_a_save_by_a_purged_account_is_401(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    qa.db.deleted_users.add(qa.api.owner)
    response = save(qa, {"analysis_run_id": answer["analysis_run_id"], "title": "Stores"})
    assert_error_shape(response, 401, "unauthorized")


def test_a_save_caught_in_a_deadlock_is_503_and_saves_nothing(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    qa.db.fail_on[insights_repo._INSERT_SQL] = lambda: psycopg.errors.DeadlockDetected("x")
    response = save(qa, {"analysis_run_id": answer["analysis_run_id"], "title": "Stores"})
    assert_error_shape(response, 503, "service_unavailable")
    assert qa.db.state.insights == {}


# ----- edit -----


def test_each_field_is_edited_and_the_rest_stays(build_qa: QaFactory) -> None:
    qa, _, insight = saved(build_qa, note="First note")
    iid = insight["id"]
    renamed = edit(qa, iid, {"title": " New title "})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json() == {**insight, "title": "New title"}
    pinned = edit(qa, iid, {"pinned": True})
    assert pinned.json() == {**insight, "title": "New title", "pinned": True}
    noted = edit(qa, iid, {"note": "Second note", "pinned": False})
    assert noted.json() == {**insight, "title": "New title", "note": "Second note"}
    cleared = edit(qa, iid, {"note": None})
    assert cleared.json()["note"] is None
    blank = edit(qa, iid, {"note": "  "})
    assert blank.json()["note"] is None and blank.json()["title"] == "New title"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"title": None},
        {"title": ""},
        {"title": "x" * 121},
        {"note": "x" * 1001},
        {"pinned": None},
        {"pinned": 1},
        {"pinned": "true"},
        {"analysis_run_id": str(uuid.uuid4())},
        {"dataset_id": str(uuid.uuid4())},
        {"answer_json": {"kind": "answer"}},
        {"user_id": str(uuid.uuid4())},
    ],
)
def test_an_invalid_edit_is_422_and_changes_nothing(
    build_qa: QaFactory, body: dict[str, Any]
) -> None:
    qa, _, insight = saved(build_qa)
    assert_error_shape(edit(qa, insight["id"], body), 422, "invalid_parameters")
    [row] = qa.db.state.insights.values()
    assert (row["title"], row["note"], row["pinned"]) == ("Stores", None, False)


def test_another_users_or_a_missing_insight_is_404(build_qa: QaFactory) -> None:
    qa, _, insight = saved(build_qa)
    stranger = qa.api.stranger
    assert_error_shape(edit(qa, insight["id"], {"pinned": True}, stranger), 404, "not_found")
    assert_error_shape(remove(qa, insight["id"], stranger), 404, "not_found")
    assert_error_shape(edit(qa, uuid.uuid4(), {"pinned": True}), 404, "not_found")
    assert_error_shape(remove(qa, uuid.uuid4()), 404, "not_found")
    [row] = qa.db.state.insights.values()
    assert row["pinned"] is False


# ----- delete -----


def test_an_insight_is_deleted_once(build_qa: QaFactory) -> None:
    qa, answer, insight = saved(build_qa)
    assert remove(qa, insight["id"]).status_code == 204
    assert qa.db.state.insights == {}
    assert_error_shape(remove(qa, insight["id"]), 404, "not_found")
    # The answer can be saved again afterwards.
    body = {"analysis_run_id": answer["analysis_run_id"], "title": "Again"}
    assert save(qa, body).status_code == 201


def test_an_edit_with_the_database_down_is_503_and_changes_nothing(build_qa: QaFactory) -> None:
    qa, _, insight = saved(build_qa)
    qa.db.fail_with_operational_error(insights_repo._UPDATE_SQL)
    assert_error_shape(edit(qa, insight["id"], {"pinned": True}), 503, "service_unavailable")
    [row] = qa.db.state.insights.values()
    assert (row["title"], row["note"], row["pinned"]) == ("Stores", None, False)


def test_a_delete_with_the_database_down_is_503_and_keeps_the_insight(
    build_qa: QaFactory,
) -> None:
    qa, _, insight = saved(build_qa)
    qa.db.fail_with_operational_error(insights_repo._DELETE_SQL)
    assert_error_shape(remove(qa, insight["id"]), 503, "service_unavailable")
    assert list(qa.db.state.insights) == [uuid.UUID(insight["id"])]


# ----- deletes of the conversation and the dataset (TD-047, FR-26) -----


def test_an_insight_survives_its_conversation_delete(build_qa: QaFactory) -> None:
    qa, answer, insight = saved(build_qa)
    deleted = qa.client.delete(
        f"/api/conversations/{answer['conversation_id']}", headers=qa.api.auth(qa.api.owner)
    )
    assert deleted.status_code == 204
    [row] = qa.db.state.insights.values()
    assert row["analysis_run_id"] is None and row["answer_json"] == answer  # its own copy
    renamed = edit(qa, insight["id"], {"title": "Kept"})
    assert renamed.status_code == 200
    assert renamed.json()["analysis_run_id"] is None
    assert renamed.json()["conversation_id"] is None
    assert renamed.json()["dataset_id"] == insight["dataset_id"]
    # Its export is gone with the run's text (the website hides the button).
    assert_error_shape(export(qa, answer["analysis_run_id"]), 404, "not_found")
    assert remove(qa, insight["id"]).status_code == 204


def test_a_dataset_delete_removes_its_insights(build_qa: QaFactory) -> None:
    qa, _, _ = saved(build_qa)
    deleted = qa.client.delete(f"/api/datasets/{qa.dataset_id}", headers=qa.api.auth(qa.api.owner))
    assert deleted.status_code == 204
    assert qa.db.state.insights == {}


# ----- limits and logs -----


def test_insight_bodies_are_capped_before_parsing(build_qa: QaFactory) -> None:
    qa, _, insight = saved(build_qa)
    big = b'{"title": "x", "note": "' + b"x" * (17 * 1024) + b'"}'
    headers = {**qa.api.auth(qa.api.owner), "Content-Type": "application/json"}
    for response in (
        qa.client.post("/api/insights", content=big, headers=headers),
        qa.client.patch(f"/api/insights/{insight['id']}", content=big, headers=headers),
    ):
        assert_error_shape(response, 413, "file_too_large")
    assert_error_shape(qa.client.post("/api/insights", json={}), 401, "unauthorized")
    anonymous = qa.client.patch(f"/api/insights/{insight['id']}", json={"pinned": True})
    assert_error_shape(anonymous, 401, "unauthorized")


def test_the_largest_valid_body_fits_under_the_cap(build_qa: QaFactory) -> None:
    qa, answer = answered(build_qa, BY_STORE)
    astral = "\\ud83d\\ude00"  # one character as a 12-byte JSON escape
    body = (
        '{"analysis_run_id": "'
        + answer["analysis_run_id"]
        + '", "title": "'
        + astral * 120
        + '", "note": "'
        + astral * 1000
        + '"}'
    ).encode("ascii")
    assert len(body) < 16 * 1024
    response = qa.client.post(
        "/api/insights",
        content=body,
        headers={**qa.api.auth(qa.api.owner), "Content-Type": "application/json"},
    )
    assert response.status_code == 201, response.text


def test_titles_and_notes_are_never_logged(
    build_qa: QaFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    qa, answer = answered(build_qa, BY_STORE)
    body = {"analysis_run_id": answer["analysis_run_id"], "title": "zebra-title"}
    insight = save(qa, {**body, "note": "zebra-note"}).json()
    edit(qa, insight["id"], {"title": "zebra-new", "note": "zebra-" * 300})  # 422
    edit(qa, insight["id"], {"note": "zebra-edit"})
    assert "zebra" not in caplog.text
