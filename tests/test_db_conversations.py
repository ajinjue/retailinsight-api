"""Renaming and deleting conversations against the development database (marker db).

Covers the SQL behind PATCH and DELETE /api/conversations/{id}: a rename keeps the
conversation's place (migration 006; a new question still moves it up), the same title
writes nothing, a delete removes the messages and ratings but keeps the saved insights (their
own copy of the answer) and the runs' cost records (migration 007, TD-047) and never lowers
the daily count, another user's conversation is never touched, and a delete at the same
moment as a claim or a save neither fails them with a 500 nor deadlocks nor leaves messages
behind.

The tests commit their rows (each step is its own transaction, so now() moves on) and remove
their users at the end; every row cascades from auth.users.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.db.repositories.conversations import (
    create_conversation,
    delete_conversation,
    rename_conversation,
)
from app.db.repositories.usage import get_usage_for_day
from app.errors import NotFoundError
from app.questions.slots import SlotPool
from app.questions.store import DbQuestionStore
from app.usage import utc_today
from tests.db_cleanup import new_marked_user
from tests.test_db_datasets import TEST_DATABASE_URL, register
from tests.test_db_questions import _request, run
from tests.test_db_questions import committed as committed  # noqa: F401 - fixture

pytestmark = pytest.mark.db

PAUSE_S = 0.4  # long enough for the other connection to reach its lock


def _updated_at(w: dict[str, Any], cid: uuid.UUID) -> Any:
    with w["database"].connection() as c:
        row = c.execute("select updated_at from public.conversations where id = %s", (cid,))
        found = row.fetchone()
    return None if found is None else found[0]


def _order(w: dict[str, Any]) -> list[uuid.UUID]:
    with w["database"].connection() as c:
        rows = c.execute(
            "select id from public.conversations where user_id = %s order by updated_at desc",
            (w["user"],),
        ).fetchall()
    return [r[0] for r in rows]


def _count(w: dict[str, Any], table: str, cid: uuid.UUID) -> int:
    with w["database"].connection() as c:
        row = c.execute(
            f"select count(*) from public.{table} where conversation_id = %s",  # noqa: S608
            (cid,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _user_runs(w: dict[str, Any]) -> list[tuple[Any, ...]]:
    """The user's runs: conversation link, text columns and telemetry."""
    with w["database"].connection() as c:
        rows: list[tuple[Any, ...]] = c.execute(
            "select conversation_id, parameters_json, result_json, chart_spec_json, model,"
            " input_tokens, output_tokens, est_cost_usd, llm_ms, status, dataset_version_id"
            " from public.analysis_runs where user_id = %s order by created_at",
            (w["user"],),
        ).fetchall()
    return rows


def _assert_detached(before: list[tuple[Any, ...]], after: list[tuple[Any, ...]]) -> None:
    """Each run lost its conversation link and text and kept every telemetry column
    (model, tokens, cost, latency, status, dataset version) exactly (migration 007)."""
    assert before and len(after) == len(before)
    for old, new in zip(before, after, strict=True):
        assert new[0] is None and new[1] == {} and new[2] is None and new[3] is None
        assert new[4:] == old[4:]


def _assert_cleared(runs: list[tuple[Any, ...]]) -> None:
    """For runs saved during a race (no "before" to compare): link and text gone, the
    telemetry of tests.test_db_questions.telemetry() still there."""
    assert runs
    for conv, params, result, chart, model, tokens_in, tokens_out, _, llm_ms, _, ver in runs:
        assert conv is None and params == {} and result is None and chart is None
        assert model == "claude-opus-5-5" and (tokens_in, tokens_out, llm_ms) == (1200, 300, 900)
        assert ver is not None


def _questions_today(w: dict[str, Any]) -> int:
    with w["database"].connection() as c:
        return get_usage_for_day(c, user_id=w["user"], usage_date=utc_today()).questions


def _second_conversation(w: dict[str, Any]) -> uuid.UUID:
    with w["database"].connection() as c:
        cid = create_conversation(
            c, user_id=w["user"], dataset_id=w["new"].dataset_id, is_guest=False
        )
    assert cid is not None
    return cid


def _answer(w: dict[str, Any], cid: uuid.UUID) -> None:
    """One question claimed and saved in conversation cid (as the API does)."""
    store = DbQuestionStore(w["database"], w["settings"])
    req = _request({**w, "cid": cid})
    claimed = store.claim(req, SlotPool(4))
    assert claimed.claim is not None
    saved = store.finish(
        req, claimed.claim, run(w["new"], cid), lambda r, a: ("Sales were $10.", {"v": 1})
    )
    assert saved is not None


# ----- rename -----


def test_a_rename_keeps_the_place_and_a_new_question_moves_it_up(
    committed: dict[str, Any],
) -> None:
    """Needs migration 006 (the update trigger skips a title-only change)."""
    w = committed
    older, newer = w["cid"], _second_conversation(w)
    assert _order(w) == [newer, older]
    before = _updated_at(w, older)
    time.sleep(0.05)
    with w["database"].connection() as c:
        renamed = rename_conversation(c, user_id=w["user"], conversation_id=older, title="Q4")
    assert renamed is not None and renamed.title == "Q4"
    assert _updated_at(w, older) == before, "apply migration 006 to the development database"
    assert _order(w) == [newer, older]
    _answer(w, older)
    assert _updated_at(w, older) > before
    assert _order(w) == [older, newer]


def test_the_same_title_writes_nothing(committed: dict[str, Any]) -> None:
    """Holds with or without migration 006: no UPDATE runs, so no trigger fires."""
    w = committed
    cid = w["cid"]
    with w["database"].connection() as c:
        rename_conversation(c, user_id=w["user"], conversation_id=cid, title="Same")
    before = _updated_at(w, cid)
    time.sleep(0.05)
    with w["database"].connection() as c:
        row = rename_conversation(c, user_id=w["user"], conversation_id=cid, title="Same")
    assert row is not None and row.title == "Same"
    assert _updated_at(w, cid) == before


def test_another_users_conversation_is_never_renamed_or_deleted(
    committed: dict[str, Any],
) -> None:
    w = committed
    with w["database"].connection() as c:
        stranger = new_marked_user(c)
    w["users"].append(stranger)
    with w["database"].connection() as c:
        assert rename_conversation(c, user_id=stranger, conversation_id=w["cid"], title="x") is None
        assert not delete_conversation(c, user_id=stranger, conversation_id=w["cid"])
    assert _updated_at(w, w["cid"]) is not None


# ----- delete -----


def test_a_delete_keeps_insights_and_cost_records_and_drops_ratings(
    committed: dict[str, Any],
) -> None:
    """TD-047 (migration 007): the conversation's messages and ratings go; its insight keeps
    its own copy with no run link; its run keeps the telemetry, loses the text and the
    conversation link; the daily count never goes down."""
    w = committed
    cid = w["cid"]
    _answer(w, cid)
    snapshot = {"answer": {"headline": "Sales were $10."}, "v": 1}
    with w["database"].connection() as c:
        run_row = c.execute(
            "select id from public.analysis_runs where conversation_id = %s", (cid,)
        ).fetchone()
        assert run_row is not None
        c.execute(
            "update public.analysis_runs set result_json = %s, chart_spec_json = %s,"
            " parameters_json = %s, est_cost_usd = 0.004200 where id = %s",
            (Jsonb({"data": {"value": 10}}), Jsonb({"type": "kpi"}), Jsonb({"n": 5}), run_row[0]),
        )
        insight = c.execute(
            "insert into public.saved_insights"
            " (user_id, analysis_run_id, title, answer_json, dataset_id)"
            " values (%s, %s, 'Kept', %s, %s) returning id",
            (w["user"], run_row[0], Jsonb(snapshot), w["new"].dataset_id),
        ).fetchone()
        assert insight is not None
        c.execute(
            "insert into public.answer_feedback (analysis_run_id, user_id, rating)"
            " values (%s, %s, 1)",
            (run_row[0], w["user"]),
        )
    counted = _questions_today(w)
    assert counted >= 1
    before = _user_runs(w)
    assert len(before) == 1 and before[0][7] is not None  # a cost to keep
    with w["database"].connection() as c:
        assert delete_conversation(c, user_id=w["user"], conversation_id=cid)
    assert _count(w, "messages", cid) == 0 and _count(w, "analysis_runs", cid) == 0
    _assert_detached(before, _user_runs(w))
    with w["database"].connection() as c:
        kept = c.execute(
            "select analysis_run_id, answer_json, dataset_id, title from public.saved_insights"
            " where id = %s",
            (insight[0],),
        ).fetchone()
        ratings = c.execute(
            "select count(*) from public.answer_feedback where analysis_run_id = %s",
            (run_row[0],),
        ).fetchone()
    assert kept == (None, snapshot, w["new"].dataset_id, "Kept")
    assert ratings == (0,)
    assert _questions_today(w) == counted


def test_deleting_one_conversation_leaves_the_other_and_other_users_alone(
    committed: dict[str, Any],
) -> None:
    w = committed
    other = _second_conversation(w)
    _answer(w, w["cid"])
    _answer(w, other)
    with w["database"].connection() as c:
        stranger = new_marked_user(c)
        w["users"].append(stranger)
        their_new = register(c, stranger)
        their_cid = create_conversation(
            c, user_id=stranger, dataset_id=their_new.dataset_id, is_guest=False
        )
    assert their_cid is not None
    them = {**w, "user": stranger, "new": their_new, "cid": their_cid}
    _answer(them, their_cid)
    with w["database"].connection() as c:
        their_run = c.execute(
            "select id from public.analysis_runs where user_id = %s", (stranger,)
        ).fetchone()
        assert their_run is not None
        c.execute(
            "insert into public.saved_insights (user_id, analysis_run_id, title, answer_json,"
            " dataset_id) values (%s, %s, 'Theirs', '{}', %s)",
            (stranger, their_run[0], their_new.dataset_id),
        )
        c.execute(
            "insert into public.answer_feedback (analysis_run_id, user_id, rating)"
            " values (%s, %s, -1)",
            (their_run[0], stranger),
        )
    their_before = _user_runs(them)
    with w["database"].connection() as c:
        assert delete_conversation(c, user_id=w["user"], conversation_id=w["cid"])
    runs = _user_runs(w)
    assert sorted(r[0] is None for r in runs) == [False, True]
    assert [r[0] for r in runs if r[0] is not None] == [other]
    assert _count(w, "messages", other) == 2
    assert _user_runs(them) == their_before
    with w["database"].connection() as c:
        theirs = c.execute(
            "select (select analysis_run_id from public.saved_insights where user_id = %s),"
            " (select count(*) from public.answer_feedback where user_id = %s)",
            (stranger, stranger),
        ).fetchone()
    assert theirs == (their_run[0], 1)


# ----- a delete at the same moment as a claim or a save (two real connections) -----


def _in_thread(action: Any) -> tuple[threading.Thread, list[Any]]:
    out: list[Any] = []

    def go() -> None:
        try:
            out.append(action())
        except Exception as exc:  # noqa: BLE001 - reported to the test
            out.append(exc)

    thread = threading.Thread(target=go)
    thread.start()
    return thread, out


def test_a_delete_first_makes_the_waiting_claim_a_404_that_is_not_counted(
    committed: dict[str, Any],
) -> None:
    w = committed
    store = DbQuestionStore(w["database"], w["settings"])
    counted = _questions_today(w)
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as deleter:
        assert delete_conversation(deleter, user_id=w["user"], conversation_id=w["cid"])
        thread, out = _in_thread(lambda: store.claim(_request(w), SlotPool(4)))
        time.sleep(PAUSE_S)
        assert thread.is_alive()  # waiting for the delete's row lock
        deleter.commit()
    thread.join(10)
    assert isinstance(out[0], NotFoundError)
    assert _questions_today(w) == counted
    assert _count(w, "messages", w["cid"]) == 0


def test_a_claim_first_makes_the_delete_wait_then_both_succeed(
    committed: dict[str, Any],
) -> None:
    w = committed
    store = DbQuestionStore(w["database"], w["settings"])
    req = _request(w)
    first = store.claim(req, SlotPool(4))
    assert first.claim is not None and store.fail(req, first.claim, None, refund=False)
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as holder:
        # Hold the failed question's row: the retry's claim takes the conversation lock, then
        # waits here (within its 2 s lock wait).
        holder.execute(
            "select id from public.messages where id = %s for update", (first.claim.message_id,)
        )
        thread, out = _in_thread(lambda: store.claim(req, SlotPool(4)))
        time.sleep(PAUSE_S)
        with psycopg.connect(
            TEST_DATABASE_URL, prepare_threshold=None, autocommit=False
        ) as deleter:
            deleter.execute("set local lock_timeout = '300ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                delete_conversation(deleter, user_id=w["user"], conversation_id=w["cid"])
            deleter.rollback()
        holder.rollback()
    thread.join(10)
    assert not isinstance(out[0], Exception), out[0]
    assert out[0].kind == "run"
    with w["database"].connection() as c:
        assert delete_conversation(c, user_id=w["user"], conversation_id=w["cid"])
    assert _count(w, "messages", w["cid"]) == 0


def test_a_delete_during_the_save_waits_then_removes_the_messages_and_detaches_the_run(
    committed: dict[str, Any],
) -> None:
    w = committed
    store = DbQuestionStore(w["database"], w["settings"])
    req = _request(w)
    claimed = store.claim(req, SlotPool(4))
    assert claimed.claim is not None
    deleting: list[Any] = []

    def build(run_id: uuid.UUID, answer_id: uuid.UUID) -> tuple[str, dict[str, Any]]:
        def delete() -> bool:
            with psycopg.connect(
                TEST_DATABASE_URL, prepare_threshold=None, autocommit=False
            ) as deleter:
                deleter.execute("set local lock_timeout = '5s'")
                done = delete_conversation(deleter, user_id=w["user"], conversation_id=w["cid"])
                deleter.commit()
                return done

        thread, out = _in_thread(delete)
        time.sleep(PAUSE_S)
        assert thread.is_alive()  # the save holds the conversation row
        deleting.extend([thread, out])
        return "Sales were $10.", {"v": 1}

    saved = store.finish(req, claimed.claim, run(w["new"], w["cid"]), build)
    assert saved is not None
    thread, out = deleting
    thread.join(10)
    assert out == [True]
    assert _count(w, "messages", w["cid"]) == 0 and _count(w, "analysis_runs", w["cid"]) == 0
    _assert_cleared(_user_runs(w))  # the saved run stays as a cost record (migration 007)


def test_a_save_after_the_delete_writes_nothing(committed: dict[str, Any]) -> None:
    w = committed
    store = DbQuestionStore(w["database"], w["settings"])
    req = _request(w)
    claimed = store.claim(req, SlotPool(4))
    assert claimed.claim is not None
    with w["database"].connection() as c:
        assert delete_conversation(c, user_id=w["user"], conversation_id=w["cid"])
    with pytest.raises(NotFoundError):
        store.finish(req, claimed.claim, run(w["new"], w["cid"]), lambda r, a: ("x", {"v": 1}))
    assert _count(w, "messages", w["cid"]) == 0 and _count(w, "analysis_runs", w["cid"]) == 0


def test_a_failed_question_with_a_run_and_a_delete_never_deadlock(
    committed: dict[str, Any],
) -> None:
    """fail() takes the conversation before the message, as the delete does (review M2)."""
    w = committed
    store = DbQuestionStore(w["database"], w["settings"])
    req = _request(w)
    claimed = store.claim(req, SlotPool(4))
    assert claimed.claim is not None
    claim = claimed.claim
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=False) as deleter:
        assert delete_conversation(deleter, user_id=w["user"], conversation_id=w["cid"])
        thread, out = _in_thread(
            lambda: store.fail(req, claim, run(w["new"], w["cid"]), refund=False)
        )
        time.sleep(PAUSE_S)
        assert thread.is_alive()  # waiting for the delete, holding nothing it needs
        deleter.commit()
    thread.join(10)
    assert out == [False]
    assert _count(w, "messages", w["cid"]) == 0 and _count(w, "analysis_runs", w["cid"]) == 0
