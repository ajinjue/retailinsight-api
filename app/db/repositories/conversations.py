"""Conversations (public.conversations), always scoped to the verified user.

A conversation may be started on the user's own dataset or on a demo dataset (guests included:
asking about the demo only reads it). The access check runs inside the INSERT itself
(insert ... select ... where), so no row is written for a dataset the user may not read, even
if the dataset changes between a read and the write (TD-009).
"""

from __future__ import annotations

from uuid import UUID

import psycopg

DEFAULT_TITLE = "New conversation"  # the column default in db/migrations/001_initial.sql

_INSERT_CONVERSATION_SQL = (
    "insert into public.conversations (user_id, dataset_id, title)"
    " select %s::uuid, d.id, %s::text"
    " from public.datasets d"
    " where d.id = %s and (d.user_id = %s or d.is_demo) and d.status = 'ready'"
    " returning id"
)


def create_conversation(
    conn: psycopg.Connection, *, user_id: UUID, dataset_id: UUID, title: str = DEFAULT_TITLE
) -> UUID | None:
    """The new conversation's id, or None when the dataset is missing or not readable."""
    row = conn.execute(_INSERT_CONVERSATION_SQL, (user_id, title, dataset_id, user_id)).fetchone()
    if row is None:
        return None
    conversation_id: UUID = row[0]
    return conversation_id
