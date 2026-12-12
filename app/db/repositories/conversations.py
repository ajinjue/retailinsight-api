"""Conversations (public.conversations), always scoped to the verified user.

A conversation may be started on the user's own dataset or on a demo dataset (guests included:
asking about the demo only reads it). The access check runs inside the INSERT itself
(insert ... select ... where), so no row is written for a dataset the user may not read, even
if the dataset changes between a read and the write (TD-009).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg

DEFAULT_TITLE = "New conversation"  # the column default in db/migrations/001_initial.sql

_INSERT_CONVERSATION_SQL = (
    "insert into public.conversations (user_id, dataset_id, title)"
    " select %s::uuid, d.id, %s::text"
    " from public.datasets d"
    " where d.id = %s and (d.user_id = %s or d.is_demo) and d.status = 'ready'"
    " and (d.is_demo or not %s::boolean)"
    " returning id"
)

_CREATED_SQL = "select title, created_at from public.conversations where id = %s and user_id = %s"
_OWNED_CONVERSATION_SQL = (
    "select c.id, c.dataset_id from public.conversations c where c.id = %s and c.user_id = %s"
)
_TOUCH_SQL = "update public.conversations set updated_at = now() where id = %s and user_id = %s"


@dataclass(frozen=True)
class OwnedConversation:
    id: UUID
    dataset_id: UUID


@dataclass(frozen=True)
class ConversationInfo:
    title: str
    created_at: datetime


def create_conversation(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    dataset_id: UUID,
    title: str = DEFAULT_TITLE,
    is_guest: bool = False,
) -> UUID | None:
    """The new conversation's id, or None when the dataset is missing or not readable.
    A guest may only start one on a demo dataset (security review L1)."""
    row = conn.execute(
        _INSERT_CONVERSATION_SQL, (user_id, title, dataset_id, user_id, is_guest)
    ).fetchone()
    if row is None:
        return None
    conversation_id: UUID = row[0]
    return conversation_id


def get_conversation_info(
    conn: psycopg.Connection, *, user_id: UUID, conversation_id: UUID
) -> ConversationInfo | None:
    row = conn.execute(_CREATED_SQL, (conversation_id, user_id)).fetchone()
    return None if row is None else ConversationInfo(title=row[0], created_at=row[1])


def get_owned_conversation(
    conn: psycopg.Connection, *, user_id: UUID, conversation_id: UUID
) -> OwnedConversation | None:
    """The user's own conversation; another user's answers None, like a missing one."""
    row = conn.execute(_OWNED_CONVERSATION_SQL, (conversation_id, user_id)).fetchone()
    return None if row is None else OwnedConversation(id=row[0], dataset_id=row[1])


def touch_conversation(conn: psycopg.Connection, *, user_id: UUID, conversation_id: UUID) -> None:
    conn.execute(_TOUCH_SQL, (conversation_id, user_id))
