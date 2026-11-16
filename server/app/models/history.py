from datetime import datetime

from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UTCDateTime


class StatusHistory(Base):
    """One row per overall-status transition (plan 9.4).

    A row with from_status == to_status records a change of reason alone.
    """

    __tablename__ = "status_history"
    __table_args__ = (
        Index("ix_status_history_device_changed", "device_id", "changed_at"),
        Index("ix_status_history_changed", "changed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    from_status: Mapped[str] = mapped_column(String(16))
    to_status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(255))
    changed_at: Mapped[datetime] = mapped_column(UTCDateTime)
