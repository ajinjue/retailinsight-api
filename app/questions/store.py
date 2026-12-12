"""Questions in the database: claim, history, finish and fail (step 5.1b).

Every method opens its own short transaction and returns before any Claude call, file
download or tool run, so the 4-connection pool is never held while the slow work happens.

Claim (one transaction, under lock_questions so simultaneous requests and both server
instances are serialised):
- the conversation is not the user's -> 404 (another user's conversation looks missing);
- the client_message_id was used for different text -> 422;
- it was answered -> the saved answer (no count, no Claude call); its run is gone -> 404;
- it is pending and younger than the lease (deadline + margin) -> 409 question_in_progress;
- it failed, or it is pending and older than the lease -> run it again (counted again);
- it is new -> save it as pending and count it.
A new run needs a slot (MAX_CONCURRENT_QUESTIONS) and passes the caps (the user's
registered or guest cap, then the global cap) before anything is saved or counted; a refusal
rolls the transaction back. The slot is released whenever the claim does not end in a run.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from app.config import Settings
from app.db import Database
from app.db.repositories.analysis_runs import NewAnalysisRun, insert_analysis_run
from app.db.repositories.business_profiles import ProfileText, get_business_profile
from app.db.repositories.conversations import get_owned_conversation, touch_conversation
from app.db.repositories.messages import (
    Claim,
    NewAnswer,
    SavedTurn,
    complete_question,
    fail_question,
    find_question,
    get_saved_answer,
    insert_answer,
    insert_question,
    lock_questions,
    recent_turns,
    reclaim_question,
)
from app.db.repositories.usage import get_usage_for_day, total_questions_for_day
from app.errors import (
    DailyLimitError,
    GlobalLimitError,
    InvalidParametersError,
    NotFoundError,
    QuestionInProgressError,
    ServiceUnavailableError,
)
from app.usage import record_question, utc_today

logger = logging.getLogger(__name__)

TURNS = 6  # completed turns sent as follow-up context (PRD 9.4)
BUSY_RETRY_AFTER_S = 5
SHUTDOWN_DB_WAIT_S = 1.0
SHUTDOWN_STATEMENT_S = 1.0

DIFFERENT_TEXT_MESSAGE = "This message id was already used for a different question."
ANSWER_GONE_MESSAGE = "This answer is no longer available."
BUSY_MESSAGE = "Too many questions are being answered right now. Please try again in a moment."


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


AnswerBuilder = Callable[[UUID, UUID], tuple[str, dict[str, Any]]]


class DbQuestionStore:
    def __init__(self, database: Database, settings: Settings) -> None:
        self._db = database
        self._settings = settings

    # ----- claim -----

    def claim(self, req: QuestionRequest, slots: Slots) -> ClaimResult:
        held: list[bool] = []  # set once a slot is taken, so every failure releases it
        try:
            with self._db.connection() as conn:
                return self._claim(conn, req, slots, held)
        except BaseException:
            if held:
                slots.release()
            raise

    def _claim(
        self, conn: Any, req: QuestionRequest, slots: Slots, held: list[bool]
    ) -> ClaimResult:
        lock_questions(conn)
        conversation = get_owned_conversation(
            conn, user_id=req.user_id, conversation_id=req.conversation_id
        )
        if conversation is None:
            raise NotFoundError
        saved = find_question(
            conn,
            user_id=req.user_id,
            conversation_id=req.conversation_id,
            client_message_id=req.client_message_id,
            lease_s=self._settings.question_lease_s,
        )
        if saved is not None:
            if saved.content != req.content:
                raise InvalidParametersError(DIFFERENT_TEXT_MESSAGE)
            if saved.status == "complete":
                return ClaimResult("answered", answer=self._saved(conn, req, saved))
            if saved.status == "pending" and not saved.abandoned:
                raise QuestionInProgressError
        if not slots.try_acquire():
            raise ServiceUnavailableError(BUSY_MESSAGE, retry_after=BUSY_RETRY_AFTER_S)
        held.append(True)
        self._check_caps(conn, req)
        record_question(conn, user_id=req.user_id)
        if saved is None:
            claim = insert_question(
                conn,
                user_id=req.user_id,
                conversation_id=req.conversation_id,
                client_message_id=req.client_message_id,
                content=req.content,
            )
        else:
            claim = reclaim_question(conn, user_id=req.user_id, message_id=saved.id)
        if claim is None:  # pragma: no cover - the lock and the checks above prevent it
            raise QuestionInProgressError
        return ClaimResult("run", claim=claim, dataset_id=conversation.dataset_id)

    def _saved(self, conn: Any, req: QuestionRequest, saved: Any) -> dict[str, Any]:
        answer = (
            get_saved_answer(conn, user_id=req.user_id, analysis_run_id=saved.analysis_run_id)
            if saved.analysis_run_id is not None
            else None
        )
        if answer is None:
            raise NotFoundError(ANSWER_GONE_MESSAGE)
        return answer

    def _check_caps(self, conn: Any, req: QuestionRequest) -> None:
        s = self._settings
        today = utc_today()
        cap = s.daily_questions_guest if req.is_guest else s.daily_questions_registered
        if get_usage_for_day(conn, user_id=req.user_id, usage_date=today).questions >= cap:
            raise DailyLimitError
        if total_questions_for_day(conn, usage_date=today) >= s.global_daily_questions:
            raise GlobalLimitError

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
        claim was lost (nothing is written). Database errors propagate (the caller fails the
        question and returns an error, never the unsaved answer).
        """
        try:
            with self._db.connection() as conn:
                run_id = insert_analysis_run(conn, user_id=req.user_id, run=run)
                if run_id is None:  # the dataset or conversation is gone
                    raise _LostClaimError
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
        return SavedAnswer(answer_json)

    def fail(self, req: QuestionRequest, claim: Claim, run: NewAnalysisRun | None) -> bool:
        """Record a failed question (and its run, when Claude was reached). False when the
        claim was lost meanwhile."""
        with self._db.connection() as conn:
            if not fail_question(conn, user_id=req.user_id, claim=claim):
                return False
            if run is not None:
                insert_analysis_run(conn, user_id=req.user_id, run=run)
        return True

    def fail_claims(self, claims: list[tuple[QuestionRequest, Claim]]) -> int:
        """At shutdown: mark these still-running questions failed, with short limits."""
        failed = 0
        with self._db.connection(
            wait_s=SHUTDOWN_DB_WAIT_S, statement_timeout_s=SHUTDOWN_STATEMENT_S
        ) as conn:
            for req, claim in claims:
                failed += fail_question(conn, user_id=req.user_id, claim=claim)
        return failed
