from datetime import datetime

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UTCDateTime


class DeviceStatus(Base):
    """Latest state of a device, one row per device (plan 9.2).

    While the server runs, the in-memory StateStore is the source of truth;
    this table is written in batches and read back on startup (plan 4.4).
    """

    __tablename__ = "device_status"

    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True
    )
    overall_status: Mapped[str] = mapped_column(String(16), default="unknown")
    network_status: Mapped[str | None] = mapped_column(String(16))
    agent_status: Mapped[str | None] = mapped_column(String(16))
    service_status: Mapped[str | None] = mapped_column(String(16))
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_failure_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    failure_reason: Mapped[str | None] = mapped_column(String(255))
    consecutive_failures: Mapped[int] = mapped_column(default=0)
    sleep_notified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    agent_version: Mapped[str | None] = mapped_column(String(32))
    protocol_version: Mapped[int | None]
    last_health_check_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status_message: Mapped[str | None] = mapped_column(String(255))
