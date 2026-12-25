"""Answer ratings (public.answer_feedback) and the saved answers they and CSV exports read.

Only the user's own answered runs qualify: the run has a saved assistant message, and both its
conversation and dataset version links are set. A run detached by a conversation or dataset
delete (migration 007, TD-047), a run from POST /analyze (no conversation) and another user's
run all look missing.

A rating is one row per run and user (unique (analysis_run_id, user_id)); the latest replaces
the earlier one. created_at stays the first rating's time (the table has no updated_at).
Saving a rating takes the run's dataset version, then its conversation, FOR KEY SHARE, in the
order a dataset delete cascades (version, then conversation): a delete in progress makes the
rating wait and then find the run detached (nothing saved), and a delete that starts later
waits for the rating and removes it with the conversation's other ratings.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

# Every query below repeats the qualifying rule (where r.id ... is not null).
_ANSWERED_RUN_SQL = (
    "select r.tool_name, r.parameters_json, r.dataset_version_id, a.answer_json"
    " from public.analysis_runs r"
    " join public.messages a on a.analysis_run_id = r.id and a.user_id = r.user_id"
    " and a.role = 'assistant'"
    " where r.id = %s and r.user_id = %s"
    " and r.conversation_id is not null and r.dataset_version_id is not null"
    " order by a.created_at desc limit 1"
)
_LOCK_VERSION_SQL = (
    "select v.id from public.analysis_runs r"
    " join public.dataset_versions v on v.id = r.dataset_version_id"
    " where r.id = %s and r.user_id = %s"
    " and r.conversation_id is not null and r.dataset_version_id is not null"
    " for key share of v"
)
_LOCK_CONVERSATION_SQL = (
    "select c.id from public.analysis_runs r"
    " join public.conversations c on c.id = r.conversation_id and c.user_id = r.user_id"
    " where r.id = %s and r.user_id = %s"
    " and r.conversation_id is not null and r.dataset_version_id is not null"
    " for key share of c"
)
_UPSERT_SQL = (
    "insert into public.answer_feedback (analysis_run_id, user_id, rating, comment)"
    " select r.id, r.user_id, %s::smallint, %s::text from public.analysis_runs r"
    " where r.id = %s and r.user_id = %s"
    " and r.conversation_id is not null and r.dataset_version_id is not null"
    " and exists (select 1 from public.messages a"
    " where a.analysis_run_id = r.id and a.user_id = r.user_id and a.role = 'assistant')"
    " on conflict (analysis_run_id, user_id) do update"
    " set rating = excluded.rating, comment = excluded.comment"
    " returning rating, comment"
)
_HAS_ANSWER_SQL = (
    "select 1 from public.analysis_runs r"
    " where r.id = %s and r.user_id = %s"
    " and r.conversation_id is not null and r.dataset_version_id is not null"
    " and exists (select 1 from public.messages a where a.analysis_run_id = r.id"
    " and a.user_id = r.user_id and a.role = 'assistant')"
)
_DELETE_SQL = "delete from public.answer_feedback where analysis_run_id = %s and user_id = %s"


@dataclass(frozen=True)
class AnsweredRun:
    """A qualifying run and its saved answer (the whole QuestionResponse as stored)."""

    tool_name: str
    parameters: dict[str, Any]
    version_id: UUID
    answer_json: dict[str, Any]


@dataclass(frozen=True)
class Rating:
    rating: int
    comment: str | None


def get_answered_run(
    conn: psycopg.Connection, *, user_id: UUID, run_id: UUID
) -> AnsweredRun | None:
    """The user's qualifying run with its saved answer; None when it does not qualify."""
    row = conn.execute(_ANSWERED_RUN_SQL, (run_id, user_id)).fetchone()
    if row is None or not isinstance(row[3], dict):
        return None
    parameters = row[1] if isinstance(row[1], dict) else {}
    return AnsweredRun(
        tool_name=row[0], parameters=parameters, version_id=row[2], answer_json=row[3]
    )


def lock_answered_run(conn: psycopg.Connection, *, user_id: UUID, run_id: UUID) -> bool:
    """Take the run's dataset version, then its conversation, FOR KEY SHARE (the order a
    dataset delete cascades); False when the run is not the user's or is detached. Writers of
    rows that reference a run call it in their transaction before writing; a writer whose row
    also references the dataset (saved insights) takes the dataset row first."""
    keys = (run_id, user_id)
    if conn.execute(_LOCK_VERSION_SQL, keys).fetchone() is None:
        return False
    return conn.execute(_LOCK_CONVERSATION_SQL, keys).fetchone() is not None


def save_rating(
    conn: psycopg.Connection, *, user_id: UUID, run_id: UUID, rating: int, comment: str | None
) -> Rating | None:
    """Save or replace the user's rating of a qualifying run; None when it does not qualify.
    Call it in its own transaction: the locks it takes last until the commit."""
    keys = (run_id, user_id)
    if not lock_answered_run(conn, user_id=user_id, run_id=run_id):
        return None
    row = conn.execute(_UPSERT_SQL, (rating, comment, *keys)).fetchone()
    return None if row is None else Rating(rating=int(row[0]), comment=row[1])


def delete_rating(conn: psycopg.Connection, *, user_id: UUID, run_id: UUID) -> bool:
    """Remove the user's rating of a qualifying run (none to remove is fine); False when the
    run does not qualify."""
    keys = (run_id, user_id)
    if conn.execute(_HAS_ANSWER_SQL, keys).fetchone() is None:
        return False
    conn.execute(_DELETE_SQL, keys)
    return True
