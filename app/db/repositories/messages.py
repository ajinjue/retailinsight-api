"""Questions and answers (public.messages), always scoped to the verified user.

A question is the user's message (role user, with client_message_id); its answer is an
assistant message linked to the same analysis run. The question's created_at doubles as its
claim: it is set when the question is saved or re-run, and finish and fail change the row
only while created_at still equals the claim they were given (a fence), so a run whose claim
was taken over writes nothing.

Callers serialise counted question starts with lock_questions() (transaction-scoped advisory
locks, a per-user key then a global key: they work through the transaction pooler and across
server instances), so the client_message_id cases and the daily caps cannot race. See
app/questions/store.py for the rules.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb

QuestionStatus = Literal["pending", "complete", "failed"]

_strict_dumps = partial(json.dumps, allow_nan=False, ensure_ascii=False)

# The migration that creates ops.daily_question_totals, which the claim statement reads.
TOTALS_MIGRATION = "012_daily_question_totals"


class MissingMigrationError(RuntimeError):
    """The database lacks a migration this code needs (the deploy came before the migration)."""

    def __init__(self, migration: str) -> None:
        super().__init__(f"database migration {migration} is not applied")
        self.migration = migration


# Waits for the question locks end with LockNotAvailable (55P03) after the given time.
LOCK_TIMEOUT_SQL = "select set_config('lock_timeout', %s, true)"
# The user's key first (their client_message_id cases and daily cap), then the global key
# (the global cap); always in this order, so two claims never wait on each other in a cycle.
LOCK_USER_SQL = (
    "select pg_advisory_xact_lock(hashtextextended('retailinsight:questions:' || %s::text, 0))"
)
LOCK_GLOBAL_SQL = "select pg_advisory_xact_lock(hashtextextended('retailinsight:questions', 0))"
_FIND_QUESTION_SQL = (
    "select id, status, content, created_at, analysis_run_id,"
    " created_at < now() - make_interval(secs => %s) from public.messages"
    " where conversation_id = %s and client_message_id = %s and user_id = %s and role = 'user'"
)
_FIND_QUESTION_LOCKED_SQL = _FIND_QUESTION_SQL + " for update"
_INSERT_QUESTION_SQL = (
    "insert into public.messages"
    " (conversation_id, user_id, role, content, status, client_message_id)"
    " select c.id, c.user_id, 'user', %s::text, 'pending', %s::uuid"
    " from public.conversations c where c.id = %s and c.user_id = %s"
    " on conflict (conversation_id, client_message_id) where client_message_id is not null"
    " do nothing"
    " returning id, created_at"
)
_RECLAIM_QUESTION_SQL = (
    "update public.messages set status = 'pending', created_at = clock_timestamp()"
    " where id = %s and user_id = %s and role = 'user' and status <> 'complete'"
    " returning created_at"
)
# A counted claim in one statement (one round trip under the question locks): the claim time
# (now() for a new question, as the column default; clock_timestamp() for a re-run, as
# _RECLAIM_QUESTION_SQL), the user's and the global count for its UTC day, and, only when
# both are under their caps, the insert or re-run and the count for that day. A refused
# claim writes nothing. Run it only under lock_questions(): the cap reads are then exact.
# Parameters: reclaim (the earlier question's id, or null for a new one), user_id,
# conversation_id, client_message_id, content, user_cap, global_cap, guest_cap (null for a
# registered user; for a guest, all guests' count for the day is held to it too, and a guest
# refused by it is refused as by the global cap: security review step 7.4, B-M2).
# The global and guest counts come from ops.daily_question_totals (migration 012, TD-105), which
# deleting users (the guest purge) never lowers; the counted upsert below raises them through
# 012's trigger on usage_counters, in this statement. Safety net: each cap is compared with the
# greater of the stored total and the day's live sum over usage_counters, so missing or dropped
# triggers fall back to the old sums instead of never reaching a cap.
_CLAIM_QUESTION_SQL = (
    "with t as materialized ("
    " select claim_at, (claim_at at time zone 'UTC')::date as day from (select case"
    " when %(reclaim)s::uuid is null then now() else clock_timestamp() end as claim_at) s),"
    " caps as materialized ("
    " select t.claim_at, t.day,"
    " coalesce((select u.questions from public.usage_counters u"
    " where u.user_id = %(user_id)s and u.usage_date = t.day), 0) >= %(user_cap)s"
    " as user_full,"
    " greatest(coalesce(d.questions, 0), (select coalesce(sum(u.questions), 0)"
    " from public.usage_counters u where u.usage_date = t.day)) >= %(global_cap)s"
    " or (%(guest_cap)s::int is not null and greatest(coalesce(d.guest_questions, 0),"
    " (select coalesce(sum(u.questions), 0)"
    " from public.usage_counters u join auth.users g on g.id = u.user_id"
    " where u.usage_date = t.day and g.is_anonymous)) >= %(guest_cap)s::int) as global_full"
    " from t left join ops.daily_question_totals d on d.day = t.day),"
    " ins as ("
    " insert into public.messages"
    " (conversation_id, user_id, role, content, status, client_message_id, created_at)"
    " select c.id, c.user_id, 'user', %(content)s::text, 'pending', %(cmid)s::uuid, caps.claim_at"
    " from public.conversations c cross join caps"
    " where %(reclaim)s::uuid is null and not caps.user_full and not caps.global_full"
    " and c.id = %(conversation_id)s and c.user_id = %(user_id)s"
    " on conflict (conversation_id, client_message_id) where client_message_id is not null"
    " do nothing"
    " returning id, created_at),"
    " rec as ("
    " update public.messages m set status = 'pending', created_at = caps.claim_at from caps"
    " where %(reclaim)s::uuid is not null and not caps.user_full and not caps.global_full"
    " and m.id = %(reclaim)s::uuid and m.user_id = %(user_id)s and m.role = 'user'"
    " and m.status <> 'complete'"
    " returning m.id, m.created_at),"
    " claimed as (select id, created_at from ins union all select id, created_at from rec),"
    " counted as ("
    " insert into public.usage_counters as u (user_id, usage_date, questions, uploads)"
    " select %(user_id)s, caps.day, 1, 0 from caps where exists (select 1 from claimed)"
    " on conflict (user_id, usage_date) do update set questions = u.questions + 1"
    " returning questions)"
    " select caps.user_full, caps.global_full, claimed.id, claimed.created_at,"
    " (select count(*) from counted)"
    " from caps left join claimed on true"
)
_SAVED_ANSWER_SQL = (
    "select a.id, a.answer_json from public.messages a"
    " where a.analysis_run_id = %s and a.user_id = %s and a.role = 'assistant'"
    " order by a.created_at desc limit 1"
)
_COMPLETE_QUESTION_SQL = (
    "update public.messages set status = 'complete', analysis_run_id = %s"
    " where id = %s and user_id = %s and status = 'pending' and created_at = %s"
)
_FAIL_QUESTION_SQL = (
    "update public.messages set status = 'failed'"
    " where id = %s and user_id = %s and status = 'pending' and created_at = %s"
)
# Always after its question, also after a re-run moved the question to clock_timestamp().
_INSERT_ANSWER_SQL = (
    "insert into public.messages (id, conversation_id, user_id, role, content, analysis_run_id,"
    " answer_json, status, created_at)"
    " select %s::uuid, c.id, c.user_id, 'assistant', %s::text, %s::uuid, %s::jsonb, 'complete',"
    " greatest(clock_timestamp(), %s::timestamptz + interval '1 microsecond')"
    " from public.conversations c where c.id = %s and c.user_id = %s"
    " returning id"
)
# The last completed turns: answered questions and their answers (failed and pending
# questions are left out), newest first.
_RECENT_TURNS_SQL = (
    "select m.role, m.content, m.answer_json from public.messages m"
    " where m.conversation_id = %s and m.user_id = %s and m.status = 'complete'"
    " and m.analysis_run_id is not null"
    " order by m.created_at desc, m.role desc limit %s"
)


@dataclass(frozen=True)
class SavedQuestion:
    id: UUID
    status: QuestionStatus
    content: str
    created_at: datetime
    analysis_run_id: UUID | None
    abandoned: bool  # older than the lease: the run that claimed it is presumed dead


@dataclass(frozen=True)
class Claim:
    """A question saved as pending, and the created_at that fences its run."""

    message_id: UUID
    claimed_at: datetime


@dataclass(frozen=True)
class NewAnswer:
    id: UUID  # chosen before the insert, since answer_json carries it
    conversation_id: UUID
    analysis_run_id: UUID
    content: str  # the plain-text copy
    answer_json: dict[str, Any]  # the whole QuestionResponse


@dataclass(frozen=True)
class SavedTurn:
    role: Literal["user", "assistant"]
    content: str
    answer_json: dict[str, Any] | None


def lock_user_questions(conn: psycopg.Connection, *, user_id: UUID, wait_s: float) -> None:
    """Serialise this user's question starts until the transaction ends; every lock in the
    transaction then waits at most wait_s (then LockNotAvailable)."""
    conn.execute(LOCK_TIMEOUT_SQL, (f"{int(wait_s * 1000)}ms",))
    conn.execute(LOCK_USER_SQL, (user_id,))


def lock_global_questions(conn: psycopg.Connection) -> None:
    """Serialise everyone's counting until the transaction ends (after lock_user_questions)."""
    conn.execute(LOCK_GLOBAL_SQL)


def lock_questions(conn: psycopg.Connection, *, user_id: UUID, wait_s: float) -> None:
    """Both locks: this user's question starts, then everyone's counting."""
    lock_user_questions(conn, user_id=user_id, wait_s=wait_s)
    lock_global_questions(conn)


def find_question(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    conversation_id: UUID,
    client_message_id: UUID,
    lease_s: float,
    lock: bool = False,
) -> SavedQuestion | None:
    """The user's earlier question with this client_message_id; abandoned when its claim is
    older than lease_s (database clock). With lock, the row is locked for this transaction
    (only under the question locks: plain reads never queue on a row lock)."""
    sql = _FIND_QUESTION_LOCKED_SQL if lock else _FIND_QUESTION_SQL
    row = conn.execute(sql, (lease_s, conversation_id, client_message_id, user_id)).fetchone()
    if row is None:
        return None
    return SavedQuestion(
        id=row[0],
        status=row[1],
        content=row[2],
        created_at=row[3],
        analysis_run_id=row[4],
        abandoned=bool(row[5]),
    )


def insert_question(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    conversation_id: UUID,
    client_message_id: UUID,
    content: str,
) -> Claim | None:
    """Save the question as pending; None if the conversation is not the user's (or the id
    was taken meanwhile, which lock_questions prevents)."""
    row = conn.execute(
        _INSERT_QUESTION_SQL, (content, client_message_id, conversation_id, user_id)
    ).fetchone()
    return None if row is None else Claim(message_id=row[0], claimed_at=row[1])


def reclaim_question(conn: psycopg.Connection, *, user_id: UUID, message_id: UUID) -> Claim | None:
    """Mark a failed or abandoned question pending again with a new claim time."""
    row = conn.execute(_RECLAIM_QUESTION_SQL, (message_id, user_id)).fetchone()
    return None if row is None else Claim(message_id=message_id, claimed_at=row[0])


@dataclass(frozen=True)
class CountedClaim:
    """The outcome of claim_question: a claim, or the cap that refused it (nothing written)."""

    claim: Claim | None
    refused: Literal["user", "global"] | None = None


@dataclass(frozen=True)
class NewQuestion:
    conversation_id: UUID
    client_message_id: UUID
    content: str


@dataclass(frozen=True)
class QuestionCaps:
    user: int  # the user's daily cap (registered or guest)
    total: int  # the global daily cap
    guests: int | None = None  # for a guest: all guests' daily cap, inside the global one


def claim_question(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    question: NewQuestion,
    reclaim: UUID | None,
    caps: QuestionCaps,
) -> CountedClaim:
    """Save the question as pending (or re-run the failed or abandoned one, reclaim) and
    count it for the UTC day of its claim time, in one statement, when the user's and the
    global count for that day are under their caps (the user's cap first). Only under
    lock_questions(). claim is None, with refused None, when nothing could be claimed (the
    conversation or the question is not the user's, or is complete). MissingMigrationError
    when ops.daily_question_totals does not exist (migration 012 not applied)."""
    try:
        row = conn.execute(
            _CLAIM_QUESTION_SQL,
            {
                "reclaim": reclaim,
                "user_id": user_id,
                "conversation_id": question.conversation_id,
                "cmid": question.client_message_id,
                "content": question.content,
                "user_cap": caps.user,
                "global_cap": caps.total,
                "guest_cap": caps.guests,
            },
        ).fetchone()
    except pg_errors.UndefinedTable as exc:
        if "daily_question_totals" not in (exc.diag.message_primary or str(exc)):
            raise  # another missing relation: not this migration
        raise MissingMigrationError(TOTALS_MIGRATION) from exc
    if row is None:  # pragma: no cover - the statement always returns its caps row
        raise RuntimeError("question claim returned no row")
    user_full, global_full, message_id, claimed_at, counted = row
    if user_full:
        return CountedClaim(None, "user")
    if global_full:
        return CountedClaim(None, "global")
    if message_id is None:
        return CountedClaim(None)
    if counted != 1:  # pragma: no cover - the upsert always returns its row
        raise RuntimeError("question claim was not counted")
    return CountedClaim(Claim(message_id=message_id, claimed_at=claimed_at))


def get_saved_answer(
    conn: psycopg.Connection, *, user_id: UUID, analysis_run_id: UUID
) -> dict[str, Any] | None:
    """The saved answer (answer_json) of the user's run, or None if it no longer exists."""
    row = conn.execute(_SAVED_ANSWER_SQL, (analysis_run_id, user_id)).fetchone()
    if row is None or not isinstance(row[1], dict):
        return None
    answer: dict[str, Any] = row[1]
    return answer


def complete_question(
    conn: psycopg.Connection, *, user_id: UUID, claim: Claim, analysis_run_id: UUID
) -> bool:
    """Mark the question answered, only while the claim still holds."""
    cur = conn.execute(
        _COMPLETE_QUESTION_SQL, (analysis_run_id, claim.message_id, user_id, claim.claimed_at)
    )
    return cur.rowcount == 1


def fail_question(conn: psycopg.Connection, *, user_id: UUID, claim: Claim) -> bool:
    """Mark the question failed, only while the claim still holds."""
    cur = conn.execute(_FAIL_QUESTION_SQL, (claim.message_id, user_id, claim.claimed_at))
    return cur.rowcount == 1


def insert_answer(
    conn: psycopg.Connection, *, user_id: UUID, claim: Claim, answer: NewAnswer
) -> UUID | None:
    """Save the answer after its question; None if the conversation is not the user's."""
    row = conn.execute(
        _INSERT_ANSWER_SQL,
        (
            answer.id,
            answer.content,
            answer.analysis_run_id,
            Jsonb(answer.answer_json, dumps=_strict_dumps),
            claim.claimed_at,
            answer.conversation_id,
            user_id,
        ),
    ).fetchone()
    if row is None:
        return None
    answer_id: UUID = row[0]
    return answer_id


def recent_turns(
    conn: psycopg.Connection, *, user_id: UUID, conversation_id: UUID, turns: int
) -> list[SavedTurn]:
    """The last completed turns (question and answer each), oldest first."""
    rows = conn.execute(_RECENT_TURNS_SQL, (conversation_id, user_id, turns * 2)).fetchall()
    return [
        SavedTurn(role=r[0], content=r[1], answer_json=r[2] if isinstance(r[2], dict) else None)
        for r in reversed(rows)
    ]
