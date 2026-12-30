"""Questions in the database: claim, history, finish and fail (step 5.1b).

Every method opens its own short transaction and returns before any Claude call, file
download or tool run, so the 4-connection pool is never held while the slow work happens.

Claim: first an unlocked read decides every case that needs no run; a question that will be
counted then takes a slot and is decided again in one transaction under the question locks
(the user's key, the conversation row, then the global key, so simultaneous requests and both
server instances are serialised; a wait over LOCK_WAIT_S is 503):
- the conversation is not the user's -> 404 (another user's conversation looks missing);
- the client_message_id was used for different text -> 422;
- it was answered -> the saved answer (no count, no Claude call); its run is gone -> 404;
- it is pending and younger than the lease (deadline + margin) -> 409 question_in_progress;
- it failed, or it is pending and older than the lease -> run it again (counted again);
- it is new -> save it as pending and count it.
A new run needs a slot (MAX_CONCURRENT_QUESTIONS) and passes the caps (the user's
registered or guest cap, then the global cap) for the UTC day of its claim time (the
database clock). The save (or re-run), the two cap checks and the count are one statement,
so the locks are held for four statements (TD-066 db run: every claim of the user waits for
them); a refused claim writes nothing. The slot is released whenever the claim does not end
in a run.

Refund (TD-066): a question that fails for a service reason before any billed Claude call is
given back to the day its claim counted it, in the transaction that moves it from pending to
failed. The claim fences that move, so a question is given back at most once, and only by the
run that counted it. Every running question stays counted, so the caps (the global one too)
can never be passed by questions running at once.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from psycopg import errors as pg_errors
from pydantic import ValidationError

from app.ai.context import TURNS  # completed turns sent as follow-up context (PRD 9.4)
from app.config import Settings
from app.db import Database
from app.db.repositories.analysis_runs import NewAnalysisRun, insert_analysis_run
from app.db.repositories.business_profiles import ProfileText, get_business_profile
from app.db.repositories.conversations import (
    get_owned_conversation,
    lock_owned_conversation,
    touch_conversation,
)
from app.db.repositories.messages import (
    Claim,
    MissingMigrationError,
    NewAnswer,
    NewQuestion,
    QuestionCaps,
    SavedQuestion,
    SavedTurn,
    claim_question,
    complete_question,
    fail_question,
    find_question,
    get_saved_answer,
    insert_answer,
    lock_global_questions,
    lock_user_questions,
    recent_turns,
)
from app.errors import (
    AppError,
    DailyLimitError,
    GlobalLimitError,
    InvalidParametersError,
    NotFoundError,
    QuestionInProgressError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from app.schemas.conversations import QuestionResponse
from app.usage import refund_question, utc_day

logger = logging.getLogger(__name__)

LOCK_WAIT_S = 2.0  # a claim waits at most this long for the question locks, then 503
BUSY_RETRY_AFTER_S = 5

DIFFERENT_TEXT_MESSAGE = "This message id was already used for a different question."
ANSWER_GONE_MESSAGE = "This answer is no longer available."
BUSY_MESSAGE = "Too many questions are being answered right now. Please try again in a moment."

# Failures caused by the service, not by the question or the user (TD-066). A question that
# ends in one of these before any billed Claude call is not counted. not_found (the user
# deleted the dataset or conversation while it ran) keeps its count.
SERVICE_FAILURES = frozenset(
    {"llm_busy", "llm_unavailable", "service_unavailable", "internal_error"}
)


def refundable(error: AppError | None, *, billed: bool) -> bool:
    """Whether a failed question is given back: a service failure (None: the answer could
    not be saved) with no billed Claude tokens, and no request that may have been billed
    without a reply."""
    if billed or (error is not None and error.possibly_billed):
        return False
    return error is None or error.code in SERVICE_FAILURES


class Slots(Protocol):
    def try_acquire(self) -> bool: ...

    def release(self) -> None: ...


@dataclass(frozen=True)
class QuestionRequest:
    user_id: UUID
    is_guest: bool
    conversation_id: UUID
    client_message_id: UUID
    content: str


@dataclass(frozen=True)
class ClaimResult:
    """Either a saved answer to return, or a claim to run (holding one slot)."""

    kind: Literal["answered", "run"]
    answer: dict[str, Any] | None = None
    claim: Claim | None = None
    dataset_id: UUID | None = None


@dataclass(frozen=True)
class History:
    turns: list[SavedTurn]
    profile: ProfileText | None


@dataclass(frozen=True)
class SavedAnswer:
    answer_json: dict[str, Any]


class _LostClaimError(Exception):
    """Raised inside the finish transaction to roll it back."""


class _GoneError(Exception):
    """The dataset or conversation was deleted while the question ran."""


AnswerBuilder = Callable[[UUID, UUID], tuple[str, dict[str, Any]]]


class DbQuestionStore:
    def __init__(self, database: Database, settings: Settings) -> None:
        self._db = database
        self._settings = settings

    # ----- claim -----

    def claim(self, req: QuestionRequest, slots: Slots) -> ClaimResult:
        """Decide the question, then (only when it needs a run) count and save it.

        The ownership and client_message_id cases are read first without any lock, so 404s,
        replays, 409s and 422s never queue behind other users' claims (security review M1).
        Only a question that will be counted takes a slot and the locks: the user's own key
        (their id cases and daily cap), then the global key (the global cap), each waiting
        at most LOCK_WAIT_S; every case is decided again under them.

        Lock order in that transaction: the user's advisory key, the conversation row FOR KEY
        SHARE, the global advisory key, then the question's message row FOR UPDATE. A delete
        of the conversation takes only the conversation row, so it waits for this claim (and
        then removes the new question with it), or this claim waits for the delete and finds
        no conversation: 404, before anything is counted.
        """
        with self._db.connection() as conn:
            decided = self._decide(conn, req)
        if decided is not None:
            return decided
        if not slots.try_acquire():
            raise ServiceUnavailableError(BUSY_MESSAGE, retry_after=BUSY_RETRY_AFTER_S)
        try:
            result = self._claim_locked(req)
        except ServiceUnavailableError as exc:
            slots.release()
            if isinstance(exc.__cause__, pg_errors.LockNotAvailable):
                raise ServiceUnavailableError(BUSY_MESSAGE, retry_after=BUSY_RETRY_AFTER_S) from exc
            raise
        except BaseException:
            slots.release()
            raise
        if result.kind != "run":  # decided otherwise meanwhile (for example answered)
            slots.release()
        return result

    def _claim_locked(self, req: QuestionRequest) -> ClaimResult:
        """Under the locks, as few round trips as possible (every claim of this user, and
        every counted claim, waits for them): the conversation, the global key, the
        question's row, then one statement that claims, checks the caps and counts."""
        with self._db.connection() as conn:
            lock_user_questions(conn, user_id=req.user_id, wait_s=LOCK_WAIT_S)
            # The conversation before the global key, so waiting for a delete never holds
            # up other users' claims (security review L3). Held until the claim commits.
            conversation = lock_owned_conversation(
                conn, user_id=req.user_id, conversation_id=req.conversation_id
            )
            if conversation is None:
                raise NotFoundError
            lock_global_questions(conn)
            saved = self._find(conn, req, lock=True)
            decided = self._decide_saved(conn, req, saved)
            if decided is not None:
                return decided
            # Counted on the claim's own day (the database clock), so a refund after midnight
            # gives it back to the same day. A refused cap writes nothing.
            try:
                counted = claim_question(
                    conn,
                    user_id=req.user_id,
                    question=NewQuestion(req.conversation_id, req.client_message_id, req.content),
                    reclaim=None if saved is None else saved.id,
                    caps=self._caps(req),
                )
            except MissingMigrationError as exc:
                # Deployed before migration 012 (ops.daily_question_totals): refuse every
                # counted question rather than count without the totals (TD-105).
                logger.exception("database migration %s is not applied", exc.migration)
                raise ServiceUnavailableError from exc
            except pg_errors.ForeignKeyViolation as exc:
                # Defensive: the account no longer exists. On PostgreSQL a purge cascades to
                # the conversation, so the lock above gives 404 first; as for uploads.
                raise UnauthorizedError from exc
            if counted.refused == "user":
                raise DailyLimitError
            if counted.refused == "global":
                raise GlobalLimitError
            if counted.claim is None:  # pragma: no cover - the lock and the checks above prevent it
                raise QuestionInProgressError
        return ClaimResult("run", claim=counted.claim, dataset_id=conversation.dataset_id)

    def _find(self, conn: Any, req: QuestionRequest, *, lock: bool = False) -> SavedQuestion | None:
        return find_question(
            conn,
            user_id=req.user_id,
            conversation_id=req.conversation_id,
            client_message_id=req.client_message_id,
            lease_s=self._settings.question_lease_s,
            lock=lock,
        )

    def _decide(self, conn: Any, req: QuestionRequest) -> ClaimResult | None:
        """The answer for every case that needs no run; None when a run is needed."""
        conversation = get_owned_conversation(
            conn, user_id=req.user_id, conversation_id=req.conversation_id
        )
        if conversation is None:
            raise NotFoundError
        return self._decide_saved(conn, req, self._find(conn, req))

    def _decide_saved(
        self, conn: Any, req: QuestionRequest, saved: SavedQuestion | None
    ) -> ClaimResult | None:
        """_decide for the question's row already read (None: a new question)."""
        if saved is None:
            return None
        if saved.content != req.content:
            raise InvalidParametersError(DIFFERENT_TEXT_MESSAGE)
        if saved.status == "complete":
            return ClaimResult("answered", answer=self._saved(conn, req, saved))
        if saved.status == "pending" and not saved.abandoned:
            raise QuestionInProgressError
        return None

    def _saved(self, conn: Any, req: QuestionRequest, saved: SavedQuestion) -> dict[str, Any]:
        answer = (
            get_saved_answer(conn, user_id=req.user_id, analysis_run_id=saved.analysis_run_id)
            if saved.analysis_run_id is not None
            else None
        )
        if answer is None:
            raise NotFoundError(ANSWER_GONE_MESSAGE)
        try:  # an answer saved in an older shape is refused here, never mid-stream (L3)
            QuestionResponse.model_validate(answer)
        except ValidationError as exc:
            logger.warning(
                "saved answer no longer valid", extra={"fields": {"errors": exc.error_count()}}
            )
            raise NotFoundError(ANSWER_GONE_MESSAGE) from None
        return answer

    def _caps(self, req: QuestionRequest) -> QuestionCaps:
        s = self._settings
        cap = s.daily_questions_guest if req.is_guest else s.daily_questions_registered
        guests = (
            min(s.global_daily_guest_questions, s.global_daily_questions) if req.is_guest else None
        )
        return QuestionCaps(user=cap, total=s.global_daily_questions, guests=guests)

    # ----- reads -----

    def lookup(self, req: QuestionRequest) -> dict[str, Any] | None:
        """The saved answer of this question if it has one (after a lost claim)."""
        with self._db.connection() as conn:
            saved = find_question(
                conn,
                user_id=req.user_id,
                conversation_id=req.conversation_id,
                client_message_id=req.client_message_id,
                lease_s=self._settings.question_lease_s,
            )
            if saved is None or saved.status != "complete" or saved.analysis_run_id is None:
                return None
            return get_saved_answer(
                conn, user_id=req.user_id, analysis_run_id=saved.analysis_run_id
            )

    def history(self, req: QuestionRequest, dataset_id: UUID) -> History:
        with self._db.connection() as conn:
            turns = recent_turns(
                conn, user_id=req.user_id, conversation_id=req.conversation_id, turns=TURNS
            )
            profile = get_business_profile(conn, user_id=req.user_id, dataset_id=dataset_id)
        return History(turns=turns, profile=profile)

    # ----- finish and fail -----

    def finish(
        self, req: QuestionRequest, claim: Claim, run: NewAnalysisRun, build: AnswerBuilder
    ) -> SavedAnswer | None:
        """Save run, answer and the question's status in one transaction.

        build(run_id, answer_id) gives the plain-text copy and answer_json. None when the
        claim was lost (nothing is written); NotFoundError when the dataset or conversation
        was deleted meanwhile (the question is failed). Database errors propagate (the caller
        fails the question and returns an error, never the unsaved answer).

        The conversation row is taken FOR KEY SHARE first, so a delete either waits for the
        saved answer (and removes it with the conversation) or has already removed it (gone).
        """
        try:
            with self._db.connection() as conn:
                if (
                    lock_owned_conversation(
                        conn, user_id=req.user_id, conversation_id=req.conversation_id
                    )
                    is None
                ):
                    raise _GoneError
                run_id = insert_analysis_run(conn, user_id=req.user_id, run=run)
                if run_id is None:  # the dataset or conversation is gone
                    raise _GoneError
                if not complete_question(
                    conn, user_id=req.user_id, claim=claim, analysis_run_id=run_id
                ):
                    raise _LostClaimError
                answer_id = uuid4()
                content, answer_json = build(run_id, answer_id)
                saved_id = insert_answer(
                    conn,
                    user_id=req.user_id,
                    claim=claim,
                    answer=NewAnswer(
                        id=answer_id,
                        conversation_id=req.conversation_id,
                        analysis_run_id=run_id,
                        content=content,
                        answer_json=answer_json,
                    ),
                )
                if saved_id is None:  # pragma: no cover - the conversation was checked above
                    raise _LostClaimError
                touch_conversation(conn, user_id=req.user_id, conversation_id=req.conversation_id)
        except _LostClaimError:
            logger.warning("question claim lost; answer not saved")
            return None
        except _GoneError:
            # Never left pending (security review L4): failed if it still exists, then 404.
            # Deleted by the user: it keeps its count.
            self.fail(req, claim, None, refund=False)
            raise NotFoundError from None
        return SavedAnswer(answer_json)

    def fail(
        self, req: QuestionRequest, claim: Claim, run: NewAnalysisRun | None, *, refund: bool
    ) -> bool:
        """Record a failed question (and its run, when Claude was reached). False when the
        claim was lost meanwhile, or the conversation was deleted.

        With refund, the question is given back to the day its claim counted it, in the same
        transaction and only when this claim still held it (TD-066): at most once.

        With a run, the conversation row is taken FOR KEY SHARE first, as in finish: the run
        insert needs it, and taking it after the message row could deadlock with a delete
        (which holds the conversation, then removes the messages; security review M2).
        """
        with self._db.connection() as conn:
            if (
                run is not None
                and lock_owned_conversation(
                    conn, user_id=req.user_id, conversation_id=req.conversation_id
                )
                is None
            ):
                return False  # deleted: its messages are gone with it
            if not fail_question(conn, user_id=req.user_id, claim=claim):
                return False
            if refund and not refund_question(
                conn, user_id=req.user_id, day=utc_day(claim.claimed_at)
            ):
                # The claim counted it in this day's row: the counters drifted (security
                # review L3). Nothing to give back; the question is still failed.
                logger.warning("question refund found nothing to give back")
            if run is not None:
                insert_analysis_run(conn, user_id=req.user_id, run=run)
        return True

    def fail_claims(self, claims: list[tuple[QuestionRequest, Claim]]) -> int:
        """At shutdown: mark these still-running questions failed, with short limits. They
        keep their count: whether their run made a billed Claude call is unknown (TD-066)."""
        failed = 0
        with self._db.connection(
            wait_s=self._settings.shutdown_db_wait_s,
            statement_timeout_s=self._settings.shutdown_statement_s,
        ) as conn:
            for req, claim in claims:
                failed += fail_question(conn, user_id=req.user_id, claim=claim)
        return failed
