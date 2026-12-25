"""Saved insights (public.saved_insights, FR-21): save, edit and delete; owner only.

An insight is saved from one of the user's own answers. The run must qualify as for ratings
(app/db/repositories/feedback.py): the user's run, with its conversation and dataset version
links set, and a saved assistant answer. Only an answer of kind "answer" qualifies, not a
clarifying question or an "unsupported" reply. Migration 007 (TD-047) asks the writer to:
- take dataset_id from the run's dataset version on the server (the run insert already
  checked the version was the user's own or a demo one), never from the client;
- copy the saved answer into answer_json, so the insight survives a conversation delete;
- refuse a detached run (conversation or version link null).

One insight per run and user (unique saved_insights_run_user_key): saving an answer again
returns the existing insight unchanged. Saving first takes FOR KEY SHARE on the run's
dataset row, then its version and its conversation (feedback.lock_answered_run): the order
delete_dataset locks them (dataset FOR UPDATE, then the cascade to versions and
conversations). The insert's foreign key on saved_insights.dataset_id needs the dataset row,
so taking it last could deadlock with a dataset delete (security review of step 6.2, L1).
A delete in progress makes the save wait and then find the run detached (nothing saved), and
a delete that starts later waits for the save.

conversation_id is read from the run, so it is null once the conversation was deleted (the
detach trigger clears the insight's run link). Edits and deletes work on detached insights.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg

from app.db.repositories.feedback import lock_answered_run

_INSERT_SQL = (
    "insert into public.saved_insights"
    " (user_id, analysis_run_id, dataset_id, answer_json, title, note)"
    " select r.user_id, r.id, v.dataset_id, a.answer_json, %s::text, %s::text"
    " from public.analysis_runs r"
    " join public.dataset_versions v on v.id = r.dataset_version_id"
    " join lateral (select m.answer_json from public.messages m"
    " where m.analysis_run_id = r.id and m.user_id = r.user_id and m.role = 'assistant'"
    " order by m.created_at desc limit 1) a on true"
    " where r.id = %s and r.user_id = %s"
    " and r.conversation_id is not null and r.dataset_version_id is not null"
    " and jsonb_typeof(a.answer_json) = 'object' and a.answer_json ->> 'kind' = 'answer'"
    " on conflict (analysis_run_id, user_id) do nothing"
    " returning id"
)
_LOCK_DATASET_SQL = (
    "select d.id from public.analysis_runs r"
    " join public.dataset_versions v on v.id = r.dataset_version_id"
    " join public.datasets d on d.id = v.dataset_id"
    " where r.id = %s and r.user_id = %s"
    " and r.conversation_id is not null and r.dataset_version_id is not null"
    " for key share of d"
)
_ID_BY_RUN_SQL = "select id from public.saved_insights where analysis_run_id = %s and user_id = %s"
_ROW_SQL = (
    "select i.id, i.analysis_run_id, r.conversation_id, i.dataset_id, i.title, i.note,"
    " i.pinned, i.created_at"
    " from public.saved_insights i"
    " left join public.analysis_runs r on r.id = i.analysis_run_id and r.user_id = i.user_id"
    " where i.id = %s and i.user_id = %s"
)
_UPDATE_SQL = (
    "update public.saved_insights set"
    " title = case when %s then %s::text else title end,"
    " note = case when %s then %s::text else note end,"
    " pinned = case when %s then %s::boolean else pinned end"
    " where id = %s and user_id = %s"
    " returning id"
)
_DELETE_SQL = "delete from public.saved_insights where id = %s and user_id = %s returning id"


@dataclass(frozen=True)
class Insight:
    id: UUID
    analysis_run_id: UUID | None
    conversation_id: UUID | None
    dataset_id: UUID | None
    title: str
    note: str | None
    pinned: bool
    created_at: datetime


@dataclass(frozen=True)
class InsightUpdate:
    """The fields a PATCH gave (a field left out keeps its value)."""

    fields: frozenset[str]
    title: str | None = None
    note: str | None = None
    pinned: bool | None = None


def save_insight(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    run_id: UUID,
    title: str,
    note: str | None,
) -> tuple[Insight, bool] | None:
    """Save the user's answer as an insight: (insight, True) when new, (the existing insight,
    False) when the answer was already saved, None when the run does not qualify. Call it in
    its own transaction: the locks it takes last until the commit."""
    if conn.execute(_LOCK_DATASET_SQL, (run_id, user_id)).fetchone() is None:
        return None
    if not lock_answered_run(conn, user_id=user_id, run_id=run_id):
        return None
    row = conn.execute(_INSERT_SQL, (title, note, run_id, user_id)).fetchone()
    created = row is not None
    if row is None:
        row = conn.execute(_ID_BY_RUN_SQL, (run_id, user_id)).fetchone()
        if row is None:  # not an answer (a clarification or an "unsupported" reply)
            return None
    insight = get_insight(conn, user_id=user_id, insight_id=row[0])
    return None if insight is None else (insight, created)


def get_insight(conn: psycopg.Connection, *, user_id: UUID, insight_id: UUID) -> Insight | None:
    row = conn.execute(_ROW_SQL, (insight_id, user_id)).fetchone()
    if row is None:
        return None
    return Insight(
        id=row[0],
        analysis_run_id=row[1],
        conversation_id=row[2],
        dataset_id=row[3],
        title=row[4],
        note=row[5],
        pinned=bool(row[6]),
        created_at=row[7],
    )


def update_insight(
    conn: psycopg.Connection, *, user_id: UUID, insight_id: UUID, update: InsightUpdate
) -> Insight | None:
    """Apply the given fields to the user's insight; None when it is not theirs or missing."""
    fields = update.fields
    params = (
        "title" in fields,
        update.title,
        "note" in fields,
        update.note,
        "pinned" in fields,
        update.pinned,
        insight_id,
        user_id,
    )
    if conn.execute(_UPDATE_SQL, params).fetchone() is None:
        return None
    return get_insight(conn, user_id=user_id, insight_id=insight_id)


def delete_insight(conn: psycopg.Connection, *, user_id: UUID, insight_id: UUID) -> bool:
    """Delete the user's insight; False when it is not theirs or missing."""
    return conn.execute(_DELETE_SQL, (insight_id, user_id)).fetchone() is not None
