from datetime import datetime

from sqlalchemy import Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UTCDateTime

BACKUP_SCHEDULED = "scheduled"
BACKUP_MANUAL = "manual"

BACKUP_SUCCEEDED = "succeeded"
BACKUP_FAILED = "failed"

COPY_SUCCEEDED = "succeeded"
COPY_FAILED = "failed"
# The local backup is recorded; its copy to the second location is under way.
# A plain string column, so no migration. A record a crash left like this is
# settled as failed when the server starts (BackupService.settle_unfinished).
COPY_RUNNING = "copying"
# No copy directory configured, or no local backup to copy.
COPY_SKIPPED = "skipped"

# `requested_by` of the daily backup.
BACKUP_SCHEDULER = "scheduler"


class Backup(Base):
    """The result of one database backup (plan 9.11), written when the local
    backup ends; a copy to the second location updates it when that ends.

    Not a task: tasks belong to a device and are deleted with it.
    """

    __tablename__ = "backups"
    __table_args__ = (Index("ix_backups_started", "started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime] = mapped_column(UTCDateTime)
    trigger: Mapped[str] = mapped_column(String(16))
    # Tailscale login for a manual backup, "scheduler" for the daily one.
    requested_by: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16))
    # Without the directory; empty when the backup failed.
    file_name: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None]
    copy_status: Mapped[str] = mapped_column(String(16))
    # Why the local backup or the copy failed.
    error_message: Mapped[str | None] = mapped_column(String(500))
