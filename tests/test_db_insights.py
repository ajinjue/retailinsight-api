"""Saved insights against the development database (marker db; the owner runs these).

The routes are tested with the fake database in tests/test_insights_api.py; these tests check
the SQL: ownership, the TD-047 writer rules (dataset_id from the run's version on the server,
answer_json copied from the saved answer, detached runs refused), one insight per run and
user, the conversation delete that keeps the insight and the dataset delete that removes it
(FR-26), and a save racing a dataset delete on two connections.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from app.db.repositories.analysis_runs import insert_analysis_run
from app.db.repositories.conversations import create_conversation, delete_conversation
from app.db.repositories.datasets import delete_dataset
from app.db.repositories.insights import (
    InsightUpdate,
    delete_insight,
    get_insight,
    save_insight,
    update_insight,
)
from app.db.repositories.messages import (
    NewAnswer,
    complete_question,
    insert_answer,
    insert_question,
)
from tests.test_db_datasets import conn as conn  # noqa: F401 - fixture
from tests.test_db_datasets import new_user
from tests.test_db_feedback import _in_thread, answered
from tests.test_db_questions import run, setup

pytestmark = pytest.mark.db


def stored(conn: psycopg.Connection, insight_id: uuid.UUID) -> tuple[Any, ...] | None:
    return conn.execute(
        "select user_id, analysis_run_id, dataset_id, answer_json from public.saved_insights"
        " where id = %s",
        (insight_id,),
    ).fetchone()


def answer_of(conn: psycopg.Connection, run_id: uuid.UUID) -> Any:
    row = conn.execute(
        "select answer_json from public.messages where analysis_run_id = %s and role = 'assistant'",
        (run_id,),
    ).fetchone()
    assert row is not None
    return row[0]


def test_an_answer_is_saved_once_with_its_dataset_and_copy(conn: psycopg.Connection) -> None:
    user, run_id, (new, cid) = answered(conn)
    saved = save_insight(conn, user_id=user, run_id=run_id, title="Stores", note="n")
    assert saved is not None
    insight, created = saved
    assert created
    assert (insight.analysis_run_id, insight.conversation_id) == (run_id, cid)
    assert insight.dataset_id == new.dataset_id  # from the run's version, not the client
    assert (insight.title, insight.note, insight.pinned) == ("Stores", "n", False)
    assert stored(conn, insight.id) == (user, run_id, new.dataset_id, answer_of(conn, run_id))
    again = save_insight(conn, user_id=user, run_id=run_id, title="Other", note=None)
    assert again == (insight, False)  # unchanged
    count = conn.execute(
        "select count(*) from public.saved_insights where analysis_run_id = %s", (run_id,)
    ).fetchone()
    assert count == (1,)


def test_a_guest_saves_an_answer_on_the_demo(conn: psycopg.Connection) -> None:
    guest, run_id, (new, _) = answered(conn, demo=True)
    saved = save_insight(conn, user_id=guest, run_id=run_id, title="Demo", note=None)
    assert saved is not None and saved[0].dataset_id == new.dataset_id


def test_another_user_can_neither_save_nor_change_an_insight(conn: psycopg.Connection) -> None:
    user, run_id, _ = answered(conn)
    intruder = new_user(conn)
    assert save_insight(conn, user_id=intruder, run_id=run_id, title="x", note=None) is None
    saved = save_insight(conn, user_id=user, run_id=run_id, title="Mine", note=None)
    assert saved is not None
    iid = saved[0].id
    pin = InsightUpdate(fields=frozenset({"pinned"}), pinned=True)
    assert get_insight(conn, user_id=intruder, insight_id=iid) is None
    assert update_insight(conn, user_id=intruder, insight_id=iid, update=pin) is None
    assert not delete_insight(conn, user_id=intruder, insight_id=iid)
    mine = get_insight(conn, user_id=user, insight_id=iid)
    assert mine is not None and not mine.pinned


def test_only_an_answer_qualifies(conn: psycopg.Connection) -> None:
    user, new, cid = setup(conn)
    claim = insert_question(
        conn, user_id=user, conversation_id=cid, client_message_id=uuid.uuid4(), content="q?"
    )
    assert claim is not None
    run_id = insert_analysis_run(conn, user_id=user, run=run(new, cid))
    assert run_id is not None
    assert complete_question(conn, user_id=user, claim=claim, analysis_run_id=run_id)
    reply = {"schema_version": 1, "kind": "clarification"}
    assert insert_answer(
        conn, user_id=user, claim=claim, answer=NewAnswer(uuid.uuid4(), cid, run_id, "a", reply)
    )
    assert save_insight(conn, user_id=user, run_id=run_id, title="Q", note=None) is None


def test_fields_are_edited_one_at_a_time(conn: psycopg.Connection) -> None:
    user, run_id, _ = answered(conn)
    saved = save_insight(conn, user_id=user, run_id=run_id, title="Stores", note="n")
    assert saved is not None
    iid = saved[0].id

    def apply(**fields: Any) -> Any:
        update = InsightUpdate(fields=frozenset(fields), **fields)
        return update_insight(conn, user_id=user, insight_id=iid, update=update)

    renamed = apply(title="Renamed")
    assert (renamed.title, renamed.note, renamed.pinned) == ("Renamed", "n", False)
    pinned = apply(pinned=True)
    assert (pinned.title, pinned.note, pinned.pinned) == ("Renamed", "n", True)
    cleared = apply(note=None)
    assert (cleared.title, cleared.note, cleared.pinned) == ("Renamed", None, True)
    assert delete_insight(conn, user_id=user, insight_id=iid)
    assert not delete_insight(conn, user_id=user, insight_id=iid)


def test_a_conversation_delete_keeps_the_insight_without_its_run(
    conn: psycopg.Connection,
) -> None:
    user, run_id, (new, cid) = answered(conn)
    copy = answer_of(conn, run_id)
    saved = save_insight(conn, user_id=user, run_id=run_id, title="Stores", note=None)
    assert saved is not None
    iid = saved[0].id
    assert delete_conversation(conn, user_id=user, conversation_id=cid)
    assert stored(conn, iid) == (user, None, new.dataset_id, copy)  # migration 007
    kept = get_insight(conn, user_id=user, insight_id=iid)
    assert kept is not None and kept.analysis_run_id is None and kept.conversation_id is None
    assert save_insight(conn, user_id=user, run_id=run_id, title="Again", note=None) is None
    pin = InsightUpdate(fields=frozenset({"pinned"}), pinned=True)
    assert update_insight(conn, user_id=user, insight_id=iid, update=pin) is not None
    assert delete_insight(conn, user_id=user, insight_id=iid)


def test_a_dataset_delete_removes_its_insights(conn: psycopg.Connection) -> None:
    user, run_id, (new, _) = answered(conn)
    saved = save_insight(conn, user_id=user, run_id=run_id, title="Stores", note=None)
    assert saved is not None
    assert delete_dataset(conn, user_id=user, dataset_id=new.dataset_id) is not None
    assert stored(conn, saved[0].id) is None  # FR-26


def test_the_table_checks_still_hold(conn: psycopg.Connection) -> None:
    # The API refuses these first (CreateInsightRequest); the columns' own checks remain.
    from tests.test_db_datasets import savepoint

    user, run_id, _ = answered(conn)
    for title, note in (("", None), ("x" * 121, None), ("t", "x" * 1001)):
        with savepoint(conn), pytest.raises(psycopg.errors.CheckViolation):
            save_insight(conn, user_id=user, run_id=run_id, title=title, note=note)


# ----- migration 010 (TD-047 contract): both columns required; the three deletes -----

_RAW_INSERT = (
    "insert into public.saved_insights (user_id, analysis_run_id, title, answer_json, dataset_id)"
    " values (%s, %s, 'Raw', %s, %s)"
)


def _insights_of(conn: psycopg.Connection, user: uuid.UUID) -> int:
    row = conn.execute(
        "select count(*) from public.saved_insights where user_id = %s", (user,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_a_null_answer_or_dataset_is_refused(conn: psycopg.Connection) -> None:
    from tests.test_db_datasets import savepoint

    user, run_id, (new, _) = answered(conn)
    required = conn.execute(
        "select attname, attnotnull from pg_attribute"
        " where attrelid = 'public.saved_insights'::regclass"
        " and attname in ('answer_json', 'dataset_id') order by attname"
    ).fetchall()
    assert required == [("answer_json", True), ("dataset_id", True)]
    for answer, dataset in ((None, new.dataset_id), (Jsonb({"kind": "answer"}), None)):
        with savepoint(conn), pytest.raises(psycopg.errors.NotNullViolation):
            conn.execute(_RAW_INSERT, (user, run_id, answer, dataset))
    for not_an_object in ([], 1, "text"):  # the check still holds (same name as in 007)
        with savepoint(conn), pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(_RAW_INSERT, (user, run_id, Jsonb(not_an_object), new.dataset_id))

    saved = save_insight(conn, user_id=user, run_id=run_id, title="Stores", note=None)
    assert saved is not None
    iid = saved[0].id
    for column in ("answer_json", "dataset_id"):
        with savepoint(conn), pytest.raises(psycopg.errors.NotNullViolation):
            conn.execute(
                sql.SQL("update public.saved_insights set {} = null where id = %s").format(
                    sql.Identifier(column)
                ),
                (iid,),
            )
    assert stored(conn, iid) == (user, run_id, new.dataset_id, answer_of(conn, run_id))


@pytest.mark.parametrize("demo", [False, True], ids=["own_dataset", "guest_on_demo"])
def test_after_010_a_conversation_delete_keeps_a_complete_insight(
    conn: psycopg.Connection, demo: bool
) -> None:
    user, run_id, (new, cid) = answered(conn, demo=demo)
    copy = answer_of(conn, run_id)
    saved = save_insight(conn, user_id=user, run_id=run_id, title="Stores", note=None)
    assert saved is not None
    assert delete_conversation(conn, user_id=user, conversation_id=cid)
    assert stored(conn, saved[0].id) == (user, None, new.dataset_id, copy)


@pytest.mark.parametrize(
    "first",
    [None, "versions", "conversations"],
    ids=["as_installed", "versions_first", "conversations_first"],
)
def test_after_010_a_dataset_delete_removes_only_its_insights(
    conn: psycopg.Connection, first: str | None
) -> None:
    from tests.test_db_datasets import _cascade_order, _run_last

    if first is not None:
        _run_last(conn, "conversations" if first == "versions" else "versions")
        if _cascade_order(conn)[0] != first:
            pytest.skip("trigger oids crossed a digit boundary; name order not controllable")
    user, run_id, (new, _) = answered(conn)
    other_user, other_run, (other_new, _) = answered(conn)
    gone = save_insight(conn, user_id=user, run_id=run_id, title="Gone", note=None)
    kept = save_insight(conn, user_id=other_user, run_id=other_run, title="Kept", note=None)
    assert gone is not None and kept is not None

    assert delete_dataset(conn, user_id=user, dataset_id=new.dataset_id) is not None

    assert stored(conn, gone[0].id) is None  # FR-26
    assert stored(conn, kept[0].id) == (
        other_user,
        other_run,
        other_new.dataset_id,
        answer_of(conn, other_run),
    )


def test_after_010_a_user_delete_removes_their_insights(conn: psycopg.Connection) -> None:
    """Security review of 010, L1: the guest's insight on the demo goes through the same
    cascade as the 48-hour purge (a direct auth.users delete, so migration 002 is not needed),
    including an insight already detached by a conversation delete."""
    user, run_id, _ = answered(conn)
    guest, guest_run, (demo, _) = answered(conn, demo=True)
    detached_run, detached_cid = answered_again(conn, guest, demo)
    for who, rid in ((user, run_id), (guest, guest_run), (guest, detached_run)):
        assert save_insight(conn, user_id=who, run_id=rid, title="T", note=None) is not None
    assert delete_conversation(conn, user_id=guest, conversation_id=detached_cid)
    demo_owner = conn.execute(
        "select user_id from public.datasets where id = %s", (demo.dataset_id,)
    ).fetchone()
    assert demo_owner is not None
    survivor, survivor_run, _ = answered(conn)
    kept = save_insight(conn, user_id=survivor, run_id=survivor_run, title="K", note=None)
    assert kept is not None

    conn.execute("delete from auth.users where id = any(%s)", ([user, guest],))

    assert (_insights_of(conn, user), _insights_of(conn, guest)) == (0, 0)
    still_demo = conn.execute(
        "select is_demo, user_id from public.datasets where id = %s", (demo.dataset_id,)
    ).fetchone()
    assert still_demo == (True, demo_owner[0])
    assert stored(conn, kept[0].id) is not None


def answered_again(
    conn: psycopg.Connection, guest: uuid.UUID, demo: Any
) -> tuple[uuid.UUID, uuid.UUID]:
    """A second answered question by the guest on the demo, in a new conversation:
    (run id, conversation id)."""
    cid = create_conversation(conn, user_id=guest, dataset_id=demo.dataset_id, is_guest=True)
    assert cid is not None
    user, new = guest, demo
    claim = insert_question(
        conn, user_id=user, conversation_id=cid, client_message_id=uuid.uuid4(), content="q?"
    )
    assert claim is not None
    run_id = insert_analysis_run(conn, user_id=user, run=run(new, cid))
    assert run_id is not None
    assert complete_question(conn, user_id=user, claim=claim, analysis_run_id=run_id)
    answer = NewAnswer(uuid.uuid4(), cid, run_id, "a", {"schema_version": 1, "kind": "answer"})
    assert insert_answer(conn, user_id=user, claim=claim, answer=answer) is not None
    return run_id, cid


# ----- a save against a dataset delete, on two connections -----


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


@pytest.mark.parametrize("first", ["save", "delete"])
def test_an_insight_never_survives_a_dataset_delete(committed_answer: Any, first: str) -> None:
    url, user, run_id, dataset_id = committed_answer
    with (
        psycopg.connect(url, prepare_threshold=None) as save_conn,
        psycopg.connect(url, prepare_threshold=None) as delete_conn,
    ):

        def save() -> Any:
            saved = save_insight(save_conn, user_id=user, run_id=run_id, title="T", note=None)
            save_conn.commit()
            return saved

        def delete() -> Any:
            paths = delete_dataset(delete_conn, user_id=user, dataset_id=dataset_id)
            delete_conn.commit()
            return paths

        if first == "save":  # the save holds its locks; the delete waits for it
            assert save_insight(save_conn, user_id=user, run_id=run_id, title="T", note=None)
            thread, out = _in_thread(delete)
            time.sleep(0.5)
            assert thread.is_alive()
            save_conn.commit()
        else:  # the delete holds the rows; the save waits, then finds the run detached
            assert delete_dataset(delete_conn, user_id=user, dataset_id=dataset_id) is not None
            thread, out = _in_thread(save)
            time.sleep(0.5)
            assert thread.is_alive()
            delete_conn.commit()
        thread.join(timeout=20)
        assert "error" not in out, out.get("error")
        if first == "delete":
            assert out["result"] is None
    with psycopg.connect(url, prepare_threshold=None) as c:
        left = c.execute(
            "select count(*) from public.saved_insights where user_id = %s", (user,)
        ).fetchone()
        assert left == (0,)


def test_a_save_waiting_on_a_locked_dataset_never_deadlocks(committed_answer: Any) -> None:
    """Security review of step 6.2, L1: the delete holds the dataset row (FOR UPDATE, as
    delete_dataset starts) before the save begins. The save must wait at its first lock, the
    dataset row, not take the version and then block at the insert's dataset_id check while
    the delete's cascade waits for the version (a deadlock)."""
    url, user, run_id, dataset_id = committed_answer
    with (
        psycopg.connect(url, prepare_threshold=None) as save_conn,
        psycopg.connect(url, prepare_threshold=None) as delete_conn,
    ):
        delete_conn.execute(
            "select id from public.datasets where id = %s for update", (dataset_id,)
        )

        def save() -> Any:
            saved = save_insight(save_conn, user_id=user, run_id=run_id, title="T", note=None)
            save_conn.commit()
            return saved

        thread, out = _in_thread(save)
        time.sleep(0.5)
        assert thread.is_alive()  # waiting for the dataset row
        assert delete_dataset(delete_conn, user_id=user, dataset_id=dataset_id) is not None
        delete_conn.commit()
        thread.join(timeout=20)
        assert "error" not in out, out.get("error")  # no DeadlockDetected
        assert out["result"] is None  # the run was detached meanwhile
    with psycopg.connect(url, prepare_threshold=None) as c:
        left = c.execute(
            "select count(*) from public.saved_insights where user_id = %s", (user,)
        ).fetchone()
        assert left == (0,)
