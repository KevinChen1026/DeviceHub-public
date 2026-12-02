"""Metric history for charts (plan 7.3, 12.4).

Short ranges read raw rows (about one a minute), longer ones read rollups
(plan 4.3, 9.6). Rows are grouped into buckets wide enough that every bucket
normally holds data. A bucket without data is returned with null values: the
chart leaves a gap there instead of drawing a line down to zero (plan 4.2).
"""

import math
from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BUCKET_1D, BUCKET_5M, Metric, MetricRollup

DAY = 86400


@dataclass(frozen=True)
class RangeDef:
    span_s: int
    # None: read raw metrics; otherwise the rollup bucket to read.
    source: str | None
    # Chart bucket width in seconds; DAY means local calendar days.
    step_s: int


# The longest range of each source fits in its shortest allowed retention
# (Settings: raw >= 7 days, 5m >= 30 days, 1d >= 365 days).
RANGES: dict[str, RangeDef] = {
    "1h": RangeDef(3600, None, 120),
    "24h": RangeDef(DAY, None, 300),
    "7d": RangeDef(7 * DAY, None, 3600),
    "30d": RangeDef(30 * DAY, BUCKET_5M, 6 * 3600),
    "90d": RangeDef(90 * DAY, BUCKET_1D, DAY),
    "1y": RangeDef(365 * DAY, BUCKET_1D, DAY),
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


# Also the metric names stored in metrics_rollup.
METRICS: dict[str, MetricDef] = {
    "cpu": MetricDef("percent", (Metric.cpu_percent,), lambda r: r.cpu_percent),
    "ram": MetricDef("percent", (Metric.ram_used_bytes, Metric.ram_total_bytes), _ram_percent),
    "net_rx": MetricDef("bytes_per_second", (Metric.net_rx_bps,), lambda r: r.net_rx_bps),
    "net_tx": MetricDef("bytes_per_second", (Metric.net_tx_bps,), lambda r: r.net_tx_bps),
    "cpu_temp": MetricDef("celsius", (Metric.cpu_temp_c,), lambda r: r.cpu_temp_c),
    "disk_write": MetricDef(
        "bytes_per_second", (Metric.disk_write_bps,), lambda r: r.disk_write_bps
    ),
}


@dataclass(frozen=True)
class Sample:
    """A value to fold into a bucket. Raw rows have avg == min == max."""

    at: datetime
    avg: float
    min: float
    max: float
    # Heartbeats behind the value, so averages of averages stay fair.
    weight: int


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


def combine(samples: list[Sample]) -> tuple[float, float, float, int]:
    """Weighted average, overall min and max, and total weight."""
    weight = sum(s.weight for s in samples)
    if weight > 0:
        avg = sum(s.avg * s.weight for s in samples) / weight
    else:
        avg = sum(s.avg for s in samples) / len(samples)
    return avg, min(s.min for s in samples), max(s.max for s in samples), weight


def bucketize(samples: Iterable[Sample], edges: list[datetime]) -> list[Point]:
    """Fold samples into buckets [edges[i], edges[i+1]); the last edge is the end.

    Samples outside [edges[0], edges[-1]] are ignored; one exactly at the end
    belongs to the last bucket.
    """
    starts = edges[:-1]
    groups: dict[int, list[Sample]] = {}
    for sample in samples:
        if not edges[0] <= sample.at <= edges[-1]:
            continue
        index = min(bisect_right(starts, sample.at) - 1, len(starts) - 1)
        groups.setdefault(index, []).append(sample)
    points = []
    for index, start in enumerate(starts):
        group = groups.get(index)
        if group:
            avg, low, high, _ = combine(group)
            points.append(Point(start, avg, low, high))
        else:
            points.append(Point(start, None, None, None))
    return points


def fixed_edges(now: datetime, span_s: int, step_s: int, tz: ZoneInfo) -> list[datetime]:
    """Buckets of step_s ending at now, aligned to local clock multiples.

    Alignment keeps a chart polled again a few seconds later on the same
    buckets, and puts 6-hour buckets on local 00:00/06:00/12:00/18:00.
    """
    offset = int(now.astimezone(tz).utcoffset().total_seconds())
    end_ts = math.floor(now.timestamp())
    # The first local multiple of step_s at or after the range's start: always
    # span_s // step_s buckets, also when the start falls exactly on one.
    first = math.ceil((now.timestamp() - span_s + offset) / step_s) * step_s - offset
    edges = [datetime.fromtimestamp(ts, UTC) for ts in range(first, end_ts + 1, step_s)]
    if not edges or edges[-1] < now:
        edges.append(now)
    return edges


def local_midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(), tz).astimezone(UTC)


def day_edges(now: datetime, days: int, tz: ZoneInfo) -> list[datetime]:
    """Local calendar days, the last one being today (still in progress).

    Exactly at midnight today has not started: the last day is yesterday, which
    ends now, rather than an empty day at the end.
    """
    today = now.astimezone(tz).date()
    if local_midnight(today, tz) >= now:
        today -= timedelta(days=1)
    edges = [local_midnight(today - timedelta(days=n), tz) for n in range(days - 1, -1, -1)]
    edges.append(now)
    return edges


def _raw_samples(session: Session, device_id: int, metric: str, since: datetime):
    definition = METRICS[metric]
    rows = session.execute(
        select(Metric.collected_at, Metric.sample_count, *definition.columns)
        .where(Metric.device_id == device_id, Metric.collected_at >= since)
        .order_by(Metric.collected_at)
    )
    for row in rows:
        value = definition.value(row)
        if value is not None:
            yield Sample(row.collected_at, value, value, value, row.sample_count)


def _rollup_samples(session: Session, device_id: int, metric: str, bucket: str, since: datetime):
    rows = session.scalars(
        select(MetricRollup)
        .where(
            MetricRollup.device_id == device_id,
            MetricRollup.bucket == bucket,
            MetricRollup.metric_name == metric,
            MetricRollup.bucket_start >= since,
        )
        .order_by(MetricRollup.bucket_start)
    )
    for row in rows:
        yield Sample(
            row.bucket_start, row.avg_value, row.min_value, row.max_value, row.sample_count
        )


def metric_series(
    session: Session, device_id: int, metric: str, range_name: str, now: datetime, tz: ZoneInfo
) -> Series:
    spec = RANGES[range_name]
    if spec.step_s == DAY:
        edges = day_edges(now, spec.span_s // DAY, tz)
    else:
        edges = fixed_edges(now, spec.span_s, spec.step_s, tz)
    if spec.source is None:
        samples = _raw_samples(session, device_id, metric, edges[0])
    else:
        samples = _rollup_samples(session, device_id, metric, spec.source, edges[0])
    return Series(
        unit=METRICS[metric].unit,
        bucket_s=spec.step_s,
        start=edges[0],
        end=now,
        points=bucketize(samples, edges),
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
