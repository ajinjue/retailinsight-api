"""Answer ratings and the saved-answer lookup against the development database (marker db).

The routes and the CSV are tested with the fake database in tests/test_runs_api.py; these
tests check the SQL itself: one row per run and user, the latest rating replaces the earlier
one, ownership, and the TD-047 rule (runs detached by a conversation or dataset delete, or
without a conversation, do not qualify).
"""

from __future__ import annotations

import dataclasses
import threading
import time
import uuid
from typing import Any

import psycopg
import pytest

from app.db.repositories.analysis_runs import insert_analysis_run
from app.db.repositories.conversations import delete_conversation
from app.db.repositories.datasets import delete_dataset
from app.db.repositories.feedback import (
    Rating,
    delete_rating,
    get_answered_run,
    save_rating,
)
from app.db.repositories.messages import (
    NewAnswer,
    complete_question,
    insert_answer,
    insert_question,
)
from tests.test_db_datasets import conn as conn  # noqa: F401 - fixture
from tests.test_db_datasets import new_user
from tests.test_db_questions import run, setup

pytestmark = pytest.mark.db


def answered(conn: psycopg.Connection, *, demo: bool = False) -> tuple[uuid.UUID, Any, Any]:
    """A user's question with a saved answer; (user, run id, the dataset registration)."""
    user, new, cid = setup(conn, demo=demo)
    claim = insert_question(
        conn, user_id=user, conversation_id=cid, client_message_id=uuid.uuid4(), content="q?"
    )
    assert claim is not None
    run_id = insert_analysis_run(conn, user_id=user, run=run(new, cid))
    assert run_id is not None
    assert complete_question(conn, user_id=user, claim=claim, analysis_run_id=run_id)
    answer = NewAnswer(uuid.uuid4(), cid, run_id, "a", {"schema_version": 1, "kind": "answer"})
    assert insert_answer(conn, user_id=user, claim=claim, answer=answer) is not None
    return user, run_id, (new, cid)


def ratings(conn: psycopg.Connection, run_id: uuid.UUID) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select user_id, rating, comment from public.answer_feedback where analysis_run_id = %s",
        (run_id,),
    ).fetchall()


def test_a_rating_is_one_row_that_the_latest_replaces(conn: psycopg.Connection) -> None:
    user, run_id, _ = answered(conn)
    assert save_rating(conn, user_id=user, run_id=run_id, rating=1, comment=None) == Rating(1, None)
    saved = save_rating(conn, user_id=user, run_id=run_id, rating=-1, comment="Wrong store")
    assert saved == Rating(-1, "Wrong store")
    assert ratings(conn, run_id) == [(user, -1, "Wrong store")]
    assert delete_rating(conn, user_id=user, run_id=run_id)
    assert ratings(conn, run_id) == []
    assert delete_rating(conn, user_id=user, run_id=run_id)  # nothing to remove is fine


def test_a_guest_rates_their_own_answer_on_the_demo(conn: psycopg.Connection) -> None:
    guest, run_id, _ = answered(conn, demo=True)
    assert save_rating(conn, user_id=guest, run_id=run_id, rating=1, comment=None) is not None


def test_another_user_can_neither_rate_nor_read_an_answer(conn: psycopg.Connection) -> None:
    user, run_id, _ = answered(conn)
    intruder = new_user(conn)
    assert save_rating(conn, user_id=intruder, run_id=run_id, rating=1, comment="x") is None
    assert not delete_rating(conn, user_id=intruder, run_id=run_id)
    assert get_answered_run(conn, user_id=intruder, run_id=run_id) is None
    assert ratings(conn, run_id) == []
    found = get_answered_run(conn, user_id=user, run_id=run_id)
    assert found is not None and found.answer_json["kind"] == "answer"


def test_a_run_without_an_answer_or_a_conversation_does_not_qualify(
    conn: psycopg.Connection,
) -> None:
    user, _, (new, cid) = answered(conn)
    unanswered = insert_analysis_run(conn, user_id=user, run=run(new, cid))
    assert unanswered is not None
    no_conversation = insert_analysis_run(  # as POST /analyze records it
        conn, user_id=user, run=dataclasses.replace(run(new, cid), conversation_id=None)
    )
    assert no_conversation is not None
    for run_id in (unanswered, no_conversation):
        assert save_rating(conn, user_id=user, run_id=run_id, rating=1, comment=None) is None
        assert get_answered_run(conn, user_id=user, run_id=run_id) is None


def test_a_conversation_delete_takes_the_rating_and_detaches_the_run(
    conn: psycopg.Connection,
) -> None:
    user, run_id, (_, cid) = answered(conn)
    assert save_rating(conn, user_id=user, run_id=run_id, rating=1, comment=None) is not None
    assert delete_conversation(conn, user_id=user, conversation_id=cid)
    assert ratings(conn, run_id) == []  # migration 007
    assert save_rating(conn, user_id=user, run_id=run_id, rating=1, comment=None) is None
    assert get_answered_run(conn, user_id=user, run_id=run_id) is None
    assert not delete_rating(conn, user_id=user, run_id=run_id)


def test_a_dataset_delete_takes_the_rating_and_detaches_the_run(conn: psycopg.Connection) -> None:
    user, run_id, (new, _) = answered(conn)
    assert save_rating(conn, user_id=user, run_id=run_id, rating=-1, comment="c") is not None
    assert delete_dataset(conn, user_id=user, dataset_id=new.dataset_id) is not None
    assert ratings(conn, run_id) == []
    assert save_rating(conn, user_id=user, run_id=run_id, rating=1, comment=None) is None
    assert get_answered_run(conn, user_id=user, run_id=run_id) is None


def test_the_table_checks_still_hold(conn: psycopg.Connection) -> None:
    # The API refuses these first (FeedbackRequest); the columns' own checks remain.
    from tests.test_db_datasets import savepoint

    user, run_id, _ = answered(conn)
    for rating, comment in ((0, None), (1, "x" * 501)):
        with savepoint(conn), pytest.raises(psycopg.errors.CheckViolation):
            save_rating(conn, user_id=user, run_id=run_id, rating=rating, comment=comment)


# ----- a rating against a dataset delete, on two connections (security review L1) -----


@pytest.fixture
def committed_answer() -> Any:
    from tests.test_db_datasets import TEST_DATABASE_URL

    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None) as c:
        user, run_id, (new, _) = answered(c)
        c.commit()
    try:
        yield TEST_DATABASE_URL, user, run_id, new.dataset_id
    finally:
        with psycopg.connect(TEST_DATABASE_URL, prepare_threshold=None, autocommit=True) as c:
            c.execute("delete from auth.users where id = %s", (user,))


def _in_thread(action: Any) -> tuple[threading.Thread, dict[str, Any]]:
    out: dict[str, Any] = {}

    def go() -> None:
        try:
            out["result"] = action()
        except Exception as exc:  # noqa: BLE001 - reported to the test below
            out["error"] = exc

    thread = threading.Thread(target=go)
    thread.start()
    return thread, out


@pytest.mark.parametrize("first", ["rating", "delete"])
def test_a_rating_never_survives_a_dataset_delete(committed_answer: Any, first: str) -> None:
    url, user, run_id, dataset_id = committed_answer
    with (
        psycopg.connect(url, prepare_threshold=None) as rating_conn,
        psycopg.connect(url, prepare_threshold=None) as delete_conn,
    ):

        def rate() -> Any:
            saved = save_rating(rating_conn, user_id=user, run_id=run_id, rating=1, comment=None)
            rating_conn.commit()
            return saved

        def delete() -> Any:
            paths = delete_dataset(delete_conn, user_id=user, dataset_id=dataset_id)
            delete_conn.commit()
            return paths

        if first == "rating":  # the rating holds its locks; the delete waits for it
            assert save_rating(rating_conn, user_id=user, run_id=run_id, rating=1, comment=None)
            thread, out = _in_thread(delete)
            time.sleep(0.5)
            assert thread.is_alive()  # waiting for the rating's FOR KEY SHARE
            rating_conn.commit()
        else:  # the delete holds the rows; the rating waits, then finds the run detached
            assert delete_dataset(delete_conn, user_id=user, dataset_id=dataset_id) is not None
            thread, out = _in_thread(rate)
            time.sleep(0.5)
            assert thread.is_alive()
            delete_conn.commit()
        thread.join(timeout=20)
        assert "error" not in out, out.get("error")
        if first == "delete":
            assert out["result"] is None
    with psycopg.connect(url, prepare_threshold=None) as c:
        assert ratings(c, run_id) == []
        assert get_answered_run(c, user_id=user, run_id=run_id) is None
