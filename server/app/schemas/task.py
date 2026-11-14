from datetime import datetime

from pydantic import BaseModel


class TaskOut(BaseModel):
    id: int
    device_id: int
    device_name: str | None
    # wol (sleep, shutdown and the rest arrive with power control, plan 6.2).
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
    # Which check decided success: probe_port / agent_heartbeat / already_online.
    success_reason: str | None
    # timeout / send_failed / interrupted / internal_error
    error_code: str | None
    result_message: str | None


class TaskListOut(BaseModel):
    server_time: datetime
    tasks: list[TaskOut]
