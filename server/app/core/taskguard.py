"""What the remote task services (wake, power actions) share.

A device runs one remote task at a time, whatever its kind: a sleep cannot start
while a wake of the same device is running, and the other way round (plan 14.3).
The services are separate objects, so the rule lives here, in one place.

TaskRecorder is also where a finished task's result is written down. That write
is retried and can still fail (a locked database); a task whose result never
reached the database is closed later by close_abandoned() rather than blocking
its device for good: at once when its runner has given up on it, otherwise once
its deadline has passed.

A task that is already closed (by close_abandoned(), fail_interrupted(), or the
runner itself in an earlier step) is never written over: the first ending stands.
"""

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from app.core.timeutil import utcnow
from app.models import ACTIVE_TASK_STATUSES, TASK_FAILED, Task

log = logging.getLogger(__name__)

# Pauses between attempts to record a task's result (e.g. while the database is
# locked). After the last one the task is left running in the database, and is
# closed by the next close_abandoned() of its device.
FINISH_RETRY_DELAYS_S = (0.5, 1.0, 2.0, 5.0)
# Extra time a task is given beyond its own steps before it counts as abandoned.
DEADLINE_SLACK_S = 10.0

ERROR_INTERRUPTED = "interrupted"

# What a task is called when another one is refused because of it.
ACTION_LABEL = {
    "wol": "喚醒",
    "sleep": "睡眠",
    "shutdown": "關機",
    "shutdown_force": "強制關機",
}


def action_label(action: str) -> str:
    return ACTION_LABEL.get(action, action)


@dataclass(frozen=True)
class Outcome:
    """How a task ended. Only the task's own thread decides this."""

    status: str
    message: str
    success_reason: str | None = None
    error_code: str | None = None


class TaskGuard:
    """Shared by every remote task service of one server."""

    def __init__(self) -> None:
        # Makes "look for an unfinished task, else create one" a single step.
        self.lock = threading.Lock()
        # Tasks a runner of this process is still working on (until its result
        # is recorded or given up on). Read from worker threads.
        self.running_ids: set[int] = set()
        # Tasks whose runner is done but whose result could not be written:
        # nothing will ever finish them, so their deadline is not waited for.
        self.unrecorded: set[int] = set()

    def active(self, session, device_id: int, *, other_than: str | None = None) -> Task | None:
        """The newest unfinished task of a device; with `other_than`, the newest
        one that is not of that action."""
        query = select(Task).where(
            Task.device_id == device_id, Task.status.in_(ACTIVE_TASK_STATUSES)
        )
        if other_than is not None:
            query = query.where(Task.action != other_than)
        return session.scalar(query.order_by(Task.id.desc()))

    def close_abandoned(self, session, device_id: int) -> int:
        """Close tasks of a device that no runner of this process is working on
        and that either had their result lost (see TaskRecorder._finish) or are
        past their deadline. Returns how many; the caller commits."""
        now = utcnow()
        tasks = session.scalars(
            select(Task).where(Task.device_id == device_id, Task.status.in_(ACTIVE_TASK_STATUSES))
        ).all()
        closed = 0
        for task in tasks:
            if task.id in self.running_ids:
                continue
            lost = task.id in self.unrecorded
            if not lost and (task.deadline_at is None or task.deadline_at > now):
                continue
            # Should the caller's commit fail, the task still ends at its deadline.
            self.unrecorded.discard(task.id)
            log.warning(
                "closing %s task %s: past its deadline with no result", task.action, task.id
            )
            task.status = TASK_FAILED
            task.error_code = ERROR_INTERRUPTED
            task.result_message = (
                f"{action_label(task.action)}的結果沒有記錄下來（例如資料庫忙碌），結果不明"
            )
            task.completed_at = now
            closed += 1
        return closed


class TaskRecorder:
    """Base of the services: writes a task's outcome and cleans up after a stop."""

    kind = "task"

    def __init__(self, state, guard: TaskGuard | None = None) -> None:
        self._state = state
        self.guard = guard or TaskGuard()
        self.finish_retry_delays: tuple[float, ...] = FINISH_RETRY_DELAYS_S
        # The same objects the guard holds: one lock and one set for all services.
        self._create_lock = self.guard.lock
        self._running_ids = self.guard.running_ids
        self._stopping = False
        # Request steps that must not be cut in half (see _detached); cancelled
        # when the server stops.
        self._steps: set[asyncio.Task] = set()

    def close_abandoned(self, session, device_id: int) -> int:
        return self.guard.close_abandoned(session, device_id)

    def _detached(self, coro: Coroutine):
        """Run a request's step to its end even if the request is cancelled
        meanwhile (a client gone, a timeout): its database write and what has to
        follow it on the loop (starting the runner, a signal) belong together.
        Only stopping the service cancels it."""
        step = asyncio.ensure_future(coro)
        self._steps.add(step)
        step.add_done_callback(self._step_done)
        return asyncio.shield(step)

    def _step_done(self, step: asyncio.Task) -> None:
        self._steps.discard(step)
        # When the request is gone nobody else reads its error (a 404 or 409).
        if not step.cancelled():
            step.exception()

    def _slack_s(self) -> float:
        """Added to a task's deadline beyond its own steps: database steps that
        wait out a locked database, and recording the result."""
        return DEADLINE_SLACK_S + 2 * sum(self.finish_retry_delays)

    def _finish(self, task_id: int, outcome: Outcome) -> bool:
        """Record the outcome, retrying a few times. Never raises.

        Returns False when it could not be recorded: the task then stays
        running in the database until close_abandoned() closes it.
        """
        delays = self.finish_retry_delays
        attempt = 0
        while True:
            try:
                self._write_outcome(task_id, outcome)
                return True
            except Exception:
                if attempt == len(delays) or self._stopping:
                    log.exception(
                        "could not record the result of %s task %s (%s); it is closed "
                        "as interrupted by the next request for its device",
                        self.kind,
                        task_id,
                        outcome.status,
                    )
                    self.guard.unrecorded.add(task_id)
                    return False
                log.warning(
                    "recording the result of %s task %s failed; retrying in %gs",
                    self.kind,
                    task_id,
                    delays[attempt],
                    exc_info=True,
                )
            time.sleep(delays[attempt])
            attempt += 1
            if self._stopping:
                # The engine is about to be disposed; fail_interrupted() closes
                # the task on the next start.
                log.warning(
                    "gave up recording the result of %s task %s: stopping", self.kind, task_id
                )
                self.guard.unrecorded.add(task_id)
                return False

    def _retrying(self, step: Callable, *args):
        """Run one database step of a running task, retrying it while the
        database is locked. Raises what the last attempt raised."""
        delays = self.finish_retry_delays
        for delay in delays:
            try:
                return step(*args)
            except OperationalError:
                if self._stopping:
                    raise
                log.warning("a step of %s task failed; retrying in %gs", self.kind, delay)
            time.sleep(delay)
        return step(*args)

    def _write_outcome(self, task_id: int, outcome: Outcome) -> None:
        with self._state.session_factory.begin() as session:
            task = session.get(Task, task_id)
            if task is None:  # the device was deleted meanwhile
                return
            if task.status not in ACTIVE_TASK_STATUSES:
                # Already ended: by the runner itself in the same step that
                # decided it (power.py), or from outside (interrupted). The
                # first ending stands.
                log.info(
                    "%s task %s already ended as %s; not recording %s over it",
                    self.kind,
                    task_id,
                    task.status,
                    outcome.status,
                )
                return
            task.status = outcome.status
            task.success_reason = outcome.success_reason
            task.error_code = outcome.error_code
            task.result_message = outcome.message
            task.completed_at = utcnow()

    def fail_interrupted(self) -> int:
        """Close tasks a previous run of the server left unfinished."""
        with self._state.session_factory.begin() as session:
            result = session.execute(
                update(Task)
                .where(Task.status.in_(ACTIVE_TASK_STATUSES))
                .values(
                    status=TASK_FAILED,
                    error_code=ERROR_INTERRUPTED,
                    result_message="伺服器在任務進行中重新啟動，結果不明",
                    completed_at=utcnow(),
                )
            )
            return result.rowcount
