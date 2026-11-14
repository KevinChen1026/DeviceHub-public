"""Metric history for charts (plan 7.3, 12.4).

Raw rows are about 60 seconds apart, so they are grouped into buckets wide
enough that every bucket normally holds at least one row. A bucket without rows
is returned with null values: the chart leaves a gap there instead of drawing a
line down to zero (plan 4.2).

Rollups (plan 9.6) do not exist yet, so the longest range is what raw data
keeps: 7 days.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Metric

# range name -> (span, bucket width) in seconds
RANGES: dict[str, tuple[int, int]] = {
    "1h": (3600, 120),
    "24h": (86400, 300),
    "7d": (7 * 86400, 3600),
}


@dataclass(frozen=True)
class MetricDef:
    unit: str
    columns: tuple
    value: Callable[[Metric], float | None]


def _ram_percent(row: Metric) -> float | None:
    if row.ram_used_bytes is None or not row.ram_total_bytes:
        return None
    return row.ram_used_bytes * 100 / row.ram_total_bytes


METRICS: dict[str, MetricDef] = {
    "cpu": MetricDef("percent", (Metric.cpu_percent,), lambda r: r.cpu_percent),
    "ram": MetricDef("percent", (Metric.ram_used_bytes, Metric.ram_total_bytes), _ram_percent),
    "net_rx": MetricDef("bytes_per_second", (Metric.net_rx_bps,), lambda r: r.net_rx_bps),
    "net_tx": MetricDef("bytes_per_second", (Metric.net_tx_bps,), lambda r: r.net_tx_bps),
}


@dataclass(frozen=True)
class Point:
    t: datetime
    avg: float | None
    min: float | None
    max: float | None


@dataclass(frozen=True)
class Series:
    unit: str
    bucket_s: int
    start: datetime
    end: datetime
    points: list[Point]


def bucketize(
    samples: Iterable[tuple[datetime, float | None]], start_ts: int, end_ts: int, step: int
) -> list[Point]:
    """Group (time, value) samples into fixed buckets from start_ts to end_ts."""
    groups: dict[int, list[float]] = {}
    for at, value in samples:
        if value is None:
            continue
        ts = at.timestamp()
        if start_ts <= ts <= end_ts:
            groups.setdefault(int((ts - start_ts) // step), []).append(value)
    points = []
    for index in range((end_ts - start_ts) // step + 1):
        values = groups.get(index)
        t = datetime.fromtimestamp(start_ts + index * step, UTC)
        if values:
            points.append(Point(t, sum(values) / len(values), min(values), max(values)))
        else:
            points.append(Point(t, None, None, None))
    return points


def metric_series(
    session: Session, device_id: int, metric: str, range_name: str, now: datetime
) -> Series:
    definition = METRICS[metric]
    span, step = RANGES[range_name]
    end_ts = int(now.timestamp())
    # Align buckets to multiples of the width so a chart polled again a few
    # seconds later shows the same buckets, not shifted ones.
    start_ts = (end_ts - span) // step * step + step
    rows = session.execute(
        select(Metric.collected_at, *definition.columns)
        .where(
            Metric.device_id == device_id,
            Metric.collected_at >= datetime.fromtimestamp(start_ts, UTC),
        )
        .order_by(Metric.collected_at)
    ).all()
    points = bucketize(
        ((row.collected_at, definition.value(row)) for row in rows), start_ts, end_ts, step
    )
    return Series(
        unit=definition.unit,
        bucket_s=step,
        start=datetime.fromtimestamp(start_ts, UTC),
        end=now,
        points=points,
    )


def latest_disks(session: Session, device_id: int) -> tuple[datetime, list[dict]] | None:
    """The newest persisted disk report, for when the store has none (after a restart)."""
    row = session.execute(
        select(Metric.collected_at, Metric.extra)
        .where(Metric.device_id == device_id, Metric.extra.is_not(None))
        .order_by(Metric.collected_at.desc())
        .limit(1)
    ).first()
    if row is None or "disks" not in row.extra:
        return None
    return row.collected_at, row.extra["disks"]
