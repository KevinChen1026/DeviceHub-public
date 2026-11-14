from datetime import datetime

from sqlalchemy import Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import utcnow
from app.models.base import Base, UTCDateTime

AUDIT_DEVICE_ADDED = "device_added"
AUDIT_DEVICE_UPDATED = "device_updated"
AUDIT_DEVICE_DELETED = "device_deleted"
AUDIT_TOKEN_ISSUED = "token_issued"
AUDIT_TOKEN_REVOKED = "token_revoked"
AUDIT_TOKEN_REMOVED = "token_removed"
AUDIT_BACKUP_REQUESTED = "backup_requested"


class AuditLog(Base):
    """Who changed devices and tokens, and when.

    Rows carry names and prefixes as text, not foreign keys: the record has to
    outlive the device or token it is about. A token is never stored here, only
    its first characters.
    """

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_occurred", "occurred_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Tailscale login of the dashboard user, or "cli" for devicehub-admin.
    actor: Mapped[str] = mapped_column(String(255))
    action: Mapped[str] = mapped_column(String(32))
    # Device name (or token name for a token without a device).
    subject: Mapped[str] = mapped_column(String(64))
    detail: Mapped[str | None] = mapped_column(String(255))
