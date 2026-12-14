"""Renaming and deleting conversations against the development database (marker db).

Covers the SQL behind PATCH and DELETE /api/conversations/{id}: a rename keeps the
conversation's place (migration 006; a new question still moves it up), the same title
writes nothing, a delete cascades to messages, runs, insights and ratings but never to the
daily count, another user's conversation is never touched, and a delete at the same moment
as a claim or a save neither fails them with a 500 nor deadlocks nor leaves rows behind.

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
from tests.test_db_datasets import TEST_DATABASE_URL, new_user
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
        stranger = new_user(c)
    w["users"].append(stranger)
    with w["database"].connection() as c:
        assert rename_conversation(c, user_id=stranger, conversation_id=w["cid"], title="x") is None
        assert not delete_conversation(c, user_id=stranger, conversation_id=w["cid"])
    assert _updated_at(w, w["cid"]) is not None


# ----- delete -----


def test_a_delete_cascades_but_never_lowers_the_daily_count(committed: dict[str, Any]) -> None:
    w = committed
    cid = w["cid"]
    _answer(w, cid)
    with w["database"].connection() as c:
        run_row = c.execute(
            "select id from public.analysis_runs where conversation_id = %s", (cid,)
        ).fetchone()
        assert run_row is not None
        c.execute(
            "insert into public.saved_insights (user_id, analysis_run_id, title)"
            " values (%s, %s, 'Kept?')",
            (w["user"], run_row[0]),
        )
        c.execute(
            "insert into public.answer_feedback (analysis_run_id, user_id, rating)"
            " values (%s, %s, 1)",
            (run_row[0], w["user"]),
        )
    counted = _questions_today(w)
    assert counted >= 1
    with w["database"].connection() as c:
        assert delete_conversation(c, user_id=w["user"], conversation_id=cid)
    assert _count(w, "messages", cid) == 0 and _count(w, "analysis_runs", cid) == 0
    with w["database"].connection() as c:
        left = c.execute(
            "select (select count(*) from public.saved_insights where analysis_run_id = %s),"
            " (select count(*) from public.answer_feedback where analysis_run_id = %s)",
            (run_row[0], run_row[0]),
        ).fetchone()
    assert left == (0, 0)  # TD-047: insights and ratings go with the conversation
    assert _questions_today(w) == counted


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
    assert first.claim is not None and store.fail(req, first.claim, None)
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


def test_a_delete_during_the_save_waits_and_then_removes_everything(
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
        thread, out = _in_thread(lambda: store.fail(req, claim, run(w["new"], w["cid"])))
        time.sleep(PAUSE_S)
        assert thread.is_alive()  # waiting for the delete, holding nothing it needs
        deleter.commit()
    thread.join(10)
    assert out == [False]
    assert _count(w, "messages", w["cid"]) == 0 and _count(w, "analysis_runs", w["cid"]) == 0
