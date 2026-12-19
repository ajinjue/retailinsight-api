"""Conversations (public.conversations), always scoped to the verified user.

A conversation may be started on the user's own dataset or on a demo dataset (guests included:
asking about the demo only reads it). The access check runs inside the INSERT itself
(insert ... select ... where), so no row is written for a dataset the user may not read, even
if the dataset changes between a read and the write (TD-009).

Rename and delete filter by the verified user id; another user's conversation is the same as
a missing one. Deleting removes its messages and analysis runs, and through the runs the
insights and ratings saved from them (foreign keys; TD-047). It takes the conversation row
(FOR UPDATE, implicitly) and nothing else first, so it simply waits for a question that holds
the row FOR KEY SHARE (lock_owned_conversation) and cannot form a lock cycle with it.

The update trigger (migration 006) sets updated_at only when the title is unchanged, so a
rename keeps the conversation's place in the list. An UPDATE that changes the title never sets
updated_at: set it explicitly if the same update also changes other columns.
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
_LOCK_OWNED_CONVERSATION_SQL = _OWNED_CONVERSATION_SQL + " for key share"
_TOUCH_SQL = "update public.conversations set updated_at = now() where id = %s and user_id = %s"
# An unchanged title is not written: the update trigger would move the conversation up.
_RENAME_SQL = (
    "update public.conversations set title = %s"
    " where id = %s and user_id = %s and title is distinct from %s"
    " returning id, dataset_id, title, created_at"
)
_ROW_SQL = (
    "select id, dataset_id, title, created_at from public.conversations"
    " where id = %s and user_id = %s"
)
_DELETE_SQL = "delete from public.conversations where id = %s and user_id = %s returning id"


@dataclass(frozen=True)
class OwnedConversation:
    id: UUID
    dataset_id: UUID


@dataclass(frozen=True)
class ConversationRow:
    id: UUID
    dataset_id: UUID
    title: str
    created_at: datetime


@dataclass(frozen=True)
class ConversationInfo:
    title: str
    created_at: datetime


def create_conversation(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    dataset_id: UUID,
    is_guest: bool,
    title: str = DEFAULT_TITLE,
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


def lock_owned_conversation(
    conn: psycopg.Connection, *, user_id: UUID, conversation_id: UUID
) -> OwnedConversation | None:
    """The user's own conversation, held FOR KEY SHARE until the transaction ends.

    A delete (FOR UPDATE) waits for this lock, and this waits for a delete in progress and
    then finds no row. Renames and touches (FOR NO KEY UPDATE) are not blocked by it.
    """
    row = conn.execute(_LOCK_OWNED_CONVERSATION_SQL, (conversation_id, user_id)).fetchone()
    return None if row is None else OwnedConversation(id=row[0], dataset_id=row[1])


def rename_conversation(
    conn: psycopg.Connection, *, user_id: UUID, conversation_id: UUID, title: str
) -> ConversationRow | None:
    """The renamed conversation, or None when it is missing or another user's. The same title
    writes nothing (so updated_at and the conversation's place in the list stay)."""
    row = conn.execute(_RENAME_SQL, (title, conversation_id, user_id, title)).fetchone()
    if row is None:
        row = conn.execute(_ROW_SQL, (conversation_id, user_id)).fetchone()
    return None if row is None else ConversationRow(*row)


def delete_conversation(conn: psycopg.Connection, *, user_id: UUID, conversation_id: UUID) -> bool:
    """Delete the user's own conversation and, by cascade, its messages.

    Migration 007 (TD-047): its runs stay as cost records without the conversation link or
    their text, its ratings are deleted, and saved insights keep their own copy of the answer.
    """
    return conn.execute(_DELETE_SQL, (conversation_id, user_id)).fetchone() is not None
