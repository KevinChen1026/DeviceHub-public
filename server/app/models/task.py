from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UTCDateTime

ACTION_WOL = "wol"
ACTION_SLEEP = "sleep"
ACTION_SHUTDOWN = "shutdown"

SOURCE_WEB = "web"

TASK_PENDING = "pending"
TASK_RUNNING = "running"
TASK_AWAITING_CONFIRMATION = "awaiting_confirmation"
TASK_SUCCEEDED = "succeeded"
TASK_FAILED = "failed"
TASK_TIMEOUT = "timeout"
TASK_CANCELLED = "cancelled"

# Not finished yet: a second request for the same device and action gets this
# task back instead of a new one (plan 6.1, 9.7).
ACTIVE_TASK_STATUSES = (TASK_PENDING, TASK_RUNNING, TASK_AWAITING_CONFIRMATION)


class Task(Base):
    """One remote operation and how it ended (plan 9.7)."""

    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_device_requested", "device_id", "requested_at"),
        Index("ix_tasks_requested", "requested_at"),
        # Ids are never reused (migration 0011).
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    action: Mapped[str] = mapped_column(String(32))
    params: Mapped[dict | None] = mapped_column(JSON)
    source: Mapped[str] = mapped_column(String(16))  # web / discord / scheduler
    requested_by: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32))
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    deadline_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    parent_task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"))
    # Which check decided success: probe_port / agent_heartbeat / already_online for
    # a wake; probe_offline / already_offline for a sleep.
    success_reason: Mapped[str | None] = mapped_column(String(32))
    # Why it did not succeed: timeout / send_failed / ssh_failed / ssh_timeout /
    # blocked_by_app / aborted / confirmation_expired / interrupted / internal_error.
    error_code: Mapped[str | None] = mapped_column(String(32))
    result_message: Mapped[str | None] = mapped_column(String(255))

    # Where a multi-step task is (a shutdown: countdown / waiting / blocked /
    # forcing), kept in params so no column is needed.
    @property
    def phase(self) -> str | None:
        return (self.params or {}).get("phase")

    # When the window shown for that phase ends (the abort window, the time to
    # confirm a forced shutdown), or None.
    @property
    def phase_until(self) -> datetime | None:
        raw = (self.params or {}).get("phase_until")
        if not raw:
            return None
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
