from datetime import datetime

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UTCDateTime

BUCKET_5M = "5m"
BUCKET_1D = "1d"


class MetricRollup(Base):
    """Aggregated metrics, one row per device, bucket, metric and period (plan 9.6).

    `5m` rows are built from raw metrics, `1d` rows from `5m` rows. A daily
    bucket starts at local midnight (Settings.timezone), stored in UTC.
    """

    __tablename__ = "metrics_rollup"
    # Also the index every rollup query goes through.
    __table_args__ = (
        Index("ix_metrics_rollup_bucket_start", "bucket", "bucket_start"),
        UniqueConstraint(
            "device_id", "bucket", "metric_name", "bucket_start", name="uq_metrics_rollup"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    bucket: Mapped[str] = mapped_column(String(4))
    bucket_start: Mapped[datetime] = mapped_column(UTCDateTime)
    metric_name: Mapped[str] = mapped_column(String(16))
    avg_value: Mapped[float]
    min_value: Mapped[float]
    max_value: Mapped[float]
    # Heartbeats behind the value, used to weight averages of averages.
    sample_count: Mapped[int]
