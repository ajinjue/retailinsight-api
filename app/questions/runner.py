"""Running claimed questions in the background, so a browser that disconnects loses nothing.

Each question runs in its own daemon thread (not a ThreadPoolExecutor, whose workers are
joined at interpreter exit): a hung call can never block the process from stopping. How many
run at once is bounded by the slot pool (MAX_CONCURRENT_QUESTIONS); the slot taken by the
claim is released when the job ends, whatever happens.

A Job keeps its events (stages, then one outcome). The streaming endpoint subscribes from
the event loop and receives them through loop.call_soon_threadsafe; the JSON endpoint waits
for the outcome. If the subscriber goes away, the job carries on and saves the answer, so a
retry with the same client_message_id returns it.

Shutdown is best effort (uvicorn waits for open connections before the lifespan shutdown
runs): wait up to SHUTDOWN_WAIT_S for running jobs, then mark the rest failed (fenced), so a
retry can start at once. The lease is the real guarantee: a question whose run died stays
pending only until deadline + margin, then may run again.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace

from app.ai.orchestrator import Deps, Outcome, QuestionJob, answer_question
from app.config import Settings
from app.errors import AppError, ServiceUnavailableError
from app.questions.slots import SlotPool
from app.questions.store import DbQuestionStore
from app.schemas.conversations import Stage

logger = logging.getLogger(__name__)

SHUTTING_DOWN_MESSAGE = "The service is restarting. Please send your question again."

Event = Stage | Outcome


class Job:
    """One running question: its events and, once done, its outcome."""

    def __init__(self, question: QuestionJob) -> None:
        self.question = question
        self._lock = threading.Lock()
        self._events: list[Event] = []
        self._subscriber: tuple[asyncio.AbstractEventLoop, asyncio.Queue[Event]] | None = None
        self._done = threading.Event()
        self.outcome: Outcome | None = None

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def emit(self, event: Event) -> None:
        with self._lock:
            self._events.append(event)
            if isinstance(event, Outcome):
                self.outcome = event
            subscriber = self._subscriber
        if subscriber is not None:
            loop, queue = subscriber
            try:
                loop.call_soon_threadsafe(queue.put_nowait, event)
            except RuntimeError:  # the event loop has closed (shutdown): nobody is listening
                self.unsubscribe(queue)
        if isinstance(event, Outcome):
            self._done.set()

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[Event]:
        """A queue with every event so far, then each new one (call from the event loop)."""
        queue: asyncio.Queue[Event] = asyncio.Queue()
        with self._lock:
            for event in self._events:
                queue.put_nowait(event)
            self._subscriber = (loop, queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event] | None = None) -> None:
        """Stop sending events (only to this queue's stream, when given: a newer stream that
        subscribed meanwhile keeps its events)."""
        with self._lock:
            if queue is None or (self._subscriber is not None and self._subscriber[1] is queue):
                self._subscriber = None

    def wait(self, timeout_s: float) -> Outcome | None:
        """The outcome, or None if the job is still running after timeout_s."""
        self._done.wait(max(0.0, timeout_s))
        with self._lock:
            return self.outcome


Work = Callable[[QuestionJob, Deps, Callable[[Stage], None]], Outcome]


class QuestionRunner:
    def __init__(
        self, settings: Settings, store: DbQuestionStore, *, work: Work = answer_question
    ) -> None:
        self.store = store
        self.slots = SlotPool(settings.max_concurrent_questions)
        self._work = work
        self._lock = threading.Lock()
        self._running: set[Job] = set()
        self.closing = False

    def check_open(self) -> None:
        if self.closing:
            raise ServiceUnavailableError(SHUTTING_DOWN_MESSAGE, retry_after=5)

    def start(self, question: QuestionJob, deps: Deps) -> Job:
        """Run a claimed question that holds a slot. If the thread cannot start, the slot is
        released and the question failed (it never stays pending), and the error raised."""
        job = Job(question)
        context = contextvars.copy_context()  # keeps the request id in the job's logs
        thread = threading.Thread(
            target=context.run, args=(self._run, job, deps), name="question", daemon=True
        )
        with self._lock:
            self._running.add(job)
        try:
            thread.start()
        except Exception as exc:
            with self._lock:
                self._running.discard(job)
            self.slots.release()
            logger.exception("could not start a question")
            self._fail_quietly(job, refund=True)  # no Claude call was made (TD-066)
            raise ServiceUnavailableError from exc
        return job

    def _run(self, job: Job, deps: Deps) -> None:
        outcome: Outcome | None = None
        try:
            outcome = self._work(job.question, deps, job.emit)
            # The explanation's drafts are telemetry for the evaluation, which calls the
            # orchestrator directly: a job never holds them (TD-053, security review L1).
            outcome = replace(outcome, explanation=None)
        except Exception:
            logger.exception("question runner failed")
            # Whether a billed Claude call was made is unknown: it keeps its count (TD-066).
            self._fail_quietly(job, refund=False)
            outcome = Outcome(error=AppError())
        finally:
            with self._lock:
                self._running.discard(job)
            self.slots.release()
            job.emit(outcome if outcome is not None else Outcome(error=AppError()))

    def _fail_quietly(self, job: Job, *, refund: bool) -> None:
        try:
            self.store.fail(job.question.request, job.question.claim, None, refund=refund)
        except Exception:
            logger.exception("could not record the failed question")

    @property
    def running(self) -> int:
        with self._lock:
            return len(self._running)

    def shutdown(self, wait_s: float, *, clock: Callable[[], float] = time.monotonic) -> int:
        """Stop taking questions, wait up to wait_s, then mark the rest failed (fenced).

        Returns how many questions were marked failed. Never raises: shutdown must go on.
        """
        self.closing = True
        end = clock() + wait_s
        while clock() < end:
            with self._lock:
                if not self._running:
                    return 0
            time.sleep(0.05)
        with self._lock:
            left = [(j.question.request, j.question.claim) for j in self._running]
        if not left:
            return 0
        try:
            failed = self.store.fail_claims(left)
        except Exception:
            logger.exception("could not mark running questions failed at shutdown")
            return 0
        logger.warning("questions still running at shutdown", extra={"fields": {"count": failed}})
        return failed
