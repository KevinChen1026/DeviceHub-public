from datetime import datetime

from sqlalchemy import JSON, BigInteger, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UTCDateTime


class Metric(Base):
    """Raw metrics, one wide row per device per flush window (plan 9.5).

    Each row averages the heartbeats received since the previous flush (about
    60 seconds, plan 4.2). A window without heartbeats writes no row, so a
    missing row means "no data", never zero.
    """

    __tablename__ = "metrics"
    __table_args__ = (
        Index("ix_metrics_device_collected", "device_id", "collected_at"),
        # Retention deletes by time across all devices.
        Index("ix_metrics_collected", "collected_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    # Server time of the last heartbeat in the window.
    collected_at: Mapped[datetime] = mapped_column(UTCDateTime)
    sample_count: Mapped[int]
    cpu_percent: Mapped[float | None]
    ram_used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    ram_total_bytes: Mapped[int | None] = mapped_column(BigInteger)
    net_rx_bps: Mapped[float | None]
    net_tx_bps: Mapped[float | None]
    # Only the server's own device reports these so far (plan 10.2).
    cpu_temp_c: Mapped[float | None]
    disk_write_bps: Mapped[float | None]
    # Device-specific values, e.g. {"disks": [...]} when the window had a disk report.
    extra: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
