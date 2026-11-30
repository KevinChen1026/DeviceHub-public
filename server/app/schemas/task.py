from datetime import datetime

from pydantic import BaseModel


class TaskOut(BaseModel):
    id: int
    device_id: int
    device_name: str | None
    # wol / sleep (shutdown and the rest follow, plan 14.3).
    action: str
    # web / discord / scheduler, and who asked.
    source: str
    requested_by: str
    # pending / running / awaiting_confirmation / succeeded / failed / timeout / cancelled
    status: str
    requested_at: datetime
    started_at: datetime | None
    # When a running task gives up waiting.
    deadline_at: datetime | None
    completed_at: datetime | None
    # Which check decided success: probe_port / agent_heartbeat / already_online for
    # a wake, probe_offline / already_offline for a sleep.
    success_reason: str | None
    # timeout / send_failed / ssh_failed / ssh_timeout / blocked_by_app /
    # interrupted / internal_error
    error_code: str | None
    result_message: str | None
    # Where a multi-step task is: for a shutdown countdown / waiting / blocked /
    # forcing; null for the others.
    phase: str | None
    # When the window shown for that phase ends (cancel window, time to confirm).
    phase_until: datetime | None


class TaskListOut(BaseModel):
    server_time: datetime
    tasks: list[TaskOut]


class PowerCheckOut(BaseModel):
    """The answer to a control-channel check (a ping over SSH)."""

    ok: bool
    # A fixed sentence; what ssh printed stays in the server log.
    message: str


class AbortOut(BaseModel):
    """The answer to a request to cancel a shutdown."""

    # aborted / nothing_pending / failed / unknown, or offline when the device
    # did not answer and nothing was sent.
    outcome: str
    # A fixed sentence; what ssh printed stays in the server log.
    message: str
