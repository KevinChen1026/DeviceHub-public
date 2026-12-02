"""Rollups and retention (plan 4.3, 9.6).

Every few minutes:
- raw metrics become 5-minute rollups, one row per device and metric;
- finished local days of 5-minute rollups become daily rollups.

Once a day, data past its retention period is deleted. A source is never
deleted before it has been rolled up, so a stalled rollup cannot lose data.

Progress is the newest rollup in the table, so a restart picks up where the
last run stopped. A bucket is rolled up only once its raw rows can no longer
change: raw rows land at most one flush interval after their heartbeat, so
5-minute buckets wait `lag` past their end.

A wrong clock must not break that. If the clock ran ahead, rollups dated in the
future may exist; once the clock is corrected they would stop progress (the
newest rollup is "after" now) and make retention believe data was rolled up.
Two rules keep the guarantee in every clock scenario:
- Retention only trusts rollups that are not in the future (`coverage_end`).
- Every run first drops future-dated rollups (`drop_premature`). They are
  derived data: their sources are still there, because sources are only deleted
  below the trusted coverage, and the buckets are rolled again once they are
  really final. Rollups whose sources may already be deleted are never dropped.
A clock that is behind is the same thing seen from the other side: everything
newer than the (late) clock counts as future and is rebuilt when time gets there.
"""

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.history import METRICS, Sample, combine, local_midnight
from app.core.timeutil import utcnow
from app.models import (
    ACTIVE_TASK_STATUSES,
    BUCKET_1D,
    BUCKET_5M,
    AuditLog,
    Backup,
    Metric,
    MetricRollup,
    StatusHistory,
    Task,
)

log = logging.getLogger(__name__)

STEP_5M = 300
# How far the wall clock may run ahead of the monotonic clock before retention
# stops following it (Maintenance). NTP corrections are far smaller.
CLOCK_JUMP_TOLERANCE = timedelta(hours=1)


@dataclass(frozen=True)
class MaintenanceResult:
    rollups_5m: int = 0
    rollups_1d: int = 0
    deleted: int = 0


def _newest(session: Session, bucket: str) -> datetime | None:
    return session.scalar(
        select(MetricRollup.bucket_start)
        .where(MetricRollup.bucket == bucket)
        .order_by(MetricRollup.bucket_start.desc())
        .limit(1)
    )


def coverage_end(session: Session, bucket: str, tz: ZoneInfo, before: datetime) -> datetime | None:
    """Where rolled-up data of a bucket ends: sources before it are safe to drop.

    Rollups starting at or after `before` (the current time) are in the future
    and prove nothing.
    """
    newest = session.scalar(
        select(MetricRollup.bucket_start)
        .where(MetricRollup.bucket == bucket, MetricRollup.bucket_start < before)
        .order_by(MetricRollup.bucket_start.desc())
        .limit(1)
    )
    if newest is None:
        return None
    if bucket == BUCKET_5M:
        return newest + timedelta(seconds=STEP_5M)
    return local_midnight(newest.astimezone(tz).date() + timedelta(days=1), tz)


def _floor_5m(at: datetime) -> datetime:
    ts = int(at.timestamp())
    return datetime.fromtimestamp(ts - ts % STEP_5M, UTC)


def drop_premature(session: Session, final_until: datetime, tz: ZoneInfo) -> int:
    """Delete rollups of buckets that are not final yet (the clock was ahead).

    Only buckets whose sources still exist are dropped. Sources are deleted
    from the oldest side only, so a source exists for every bucket from the
    oldest remaining source on; with no source at all nothing is dropped.
    Logs one error for the whole run, however many devices are affected.
    """
    dropped = 0
    # Daily first: its sources are the 5-minute rows, which may be dropped below.
    first_5m = session.scalar(
        select(MetricRollup.bucket_start)
        .where(MetricRollup.bucket == BUCKET_5M)
        .order_by(MetricRollup.bucket_start)
        .limit(1)
    )
    if first_5m is not None:
        days_end = local_midnight(_last_complete_day(final_until, tz) + timedelta(days=1), tz)
        floor = local_midnight(first_5m.astimezone(tz).date(), tz)
        dropped += session.execute(
            delete(MetricRollup).where(
                MetricRollup.bucket == BUCKET_1D, MetricRollup.bucket_start >= max(days_end, floor)
            )
        ).rowcount
    first_raw = session.scalar(select(Metric.collected_at).order_by(Metric.collected_at).limit(1))
    if first_raw is not None:
        dropped += session.execute(
            delete(MetricRollup).where(
                MetricRollup.bucket == BUCKET_5M,
                MetricRollup.bucket_start >= max(final_until, _floor_5m(first_raw)),
            )
        ).rowcount
    if dropped:
        log.error(
            "rollups dated after %s exist (the system clock was ahead?); dropped %d and will "
            "roll them up again once they are final. Source data is kept until then.",
            final_until.isoformat(),
            dropped,
        )
    return dropped


def _add_rollups(
    session: Session,
    groups: dict[tuple[int, datetime, str], list[Sample]],
    bucket: str,
) -> int:
    for (device_id, start, metric), samples in groups.items():
        avg, low, high, weight = combine(samples)
        session.add(
            MetricRollup(
                device_id=device_id,
                bucket=bucket,
                bucket_start=start,
                metric_name=metric,
                avg_value=avg,
                min_value=low,
                max_value=high,
                sample_count=weight,
            )
        )
    return len(groups)


def rollup_5m(session: Session, end: datetime) -> int:
    """Roll up raw rows of every 5-minute bucket that ends by `end`."""
    newest = _newest(session, BUCKET_5M)
    if newest is not None:
        start = newest + timedelta(seconds=STEP_5M)
    else:
        first = session.scalar(select(Metric.collected_at).order_by(Metric.collected_at).limit(1))
        if first is None:
            return 0
        start = _floor_5m(first)
    if start >= end:
        return 0

    rows = session.scalars(
        select(Metric).where(Metric.collected_at >= start, Metric.collected_at < end)
    )
    groups: dict[tuple[int, datetime, str], list[Sample]] = defaultdict(list)
    for row in rows:
        bucket_start = _floor_5m(row.collected_at)
        for name, definition in METRICS.items():
            value = definition.value(row)
            if value is not None:
                groups[row.device_id, bucket_start, name].append(
                    Sample(row.collected_at, value, value, value, row.sample_count)
                )
    return _add_rollups(session, groups, BUCKET_5M)


def rollup_1d(session: Session, final_until: datetime, tz: ZoneInfo) -> int:
    """Roll up every local day that ends by `final_until` (5-minute rollups are final)."""
    newest = _newest(session, BUCKET_1D)
    if newest is not None:
        first_day = newest.astimezone(tz).date() + timedelta(days=1)
    else:
        first_5m = session.scalar(
            select(MetricRollup.bucket_start)
            .where(MetricRollup.bucket == BUCKET_5M)
            .order_by(MetricRollup.bucket_start)
            .limit(1)
        )
        if first_5m is None:
            return 0
        first_day = first_5m.astimezone(tz).date()
    last_day = _last_complete_day(final_until, tz)
    if last_day < first_day:
        return 0

    start = local_midnight(first_day, tz)
    end = local_midnight(last_day + timedelta(days=1), tz)
    rows = session.scalars(
        select(MetricRollup).where(
            MetricRollup.bucket == BUCKET_5M,
            MetricRollup.bucket_start >= start,
            MetricRollup.bucket_start < end,
        )
    )
    groups: dict[tuple[int, datetime, str], list[Sample]] = defaultdict(list)
    for row in rows:
        day_start = local_midnight(row.bucket_start.astimezone(tz).date(), tz)
        groups[row.device_id, day_start, row.metric_name].append(
            Sample(row.bucket_start, row.avg_value, row.min_value, row.max_value, row.sample_count)
        )
    return _add_rollups(session, groups, BUCKET_1D)


def _last_complete_day(limit: datetime, tz: ZoneInfo) -> date:
    """The last local day that ends at or before `limit`."""
    return limit.astimezone(tz).date() - timedelta(days=1)


def apply_retention(session: Session, now: datetime, settings: Settings) -> int:
    tz = settings.tz
    deleted = 0

    def older_than(days: int, safe_until: datetime | None) -> datetime | None:
        cutoff = now - timedelta(days=days)
        if safe_until is None:
            return None
        return min(cutoff, safe_until)

    # Cutoffs sit on bucket edges, so a bucket is never left with half its sources.
    raw_cutoff = older_than(settings.raw_retention_days, coverage_end(session, BUCKET_5M, tz, now))
    if raw_cutoff is not None:
        deleted += session.execute(
            delete(Metric).where(Metric.collected_at < _floor_5m(raw_cutoff))
        ).rowcount
    five_cutoff = older_than(
        settings.rollup_5m_retention_days, coverage_end(session, BUCKET_1D, tz, now)
    )
    if five_cutoff is not None:
        five_cutoff = local_midnight(five_cutoff.astimezone(tz).date(), tz)
        deleted += session.execute(
            delete(MetricRollup).where(
                MetricRollup.bucket == BUCKET_5M, MetricRollup.bucket_start < five_cutoff
            )
        ).rowcount
    deleted += session.execute(
        delete(MetricRollup).where(
            MetricRollup.bucket == BUCKET_1D,
            MetricRollup.bucket_start < now - timedelta(days=settings.rollup_1d_retention_days),
        )
    ).rowcount
    deleted += session.execute(
        delete(StatusHistory).where(
            StatusHistory.changed_at < now - timedelta(days=settings.status_history_retention_days)
        )
    ).rowcount
    deleted += session.execute(
        delete(AuditLog).where(
            AuditLog.occurred_at < now - timedelta(days=settings.audit_retention_days)
        )
    ).rowcount
    # Finished tasks only: one still running must keep its row for its result.
    deleted += session.execute(
        delete(Task).where(
            Task.requested_at < now - timedelta(days=settings.task_retention_days),
            Task.status.not_in(ACTIVE_TASK_STATUSES),
        )
    ).rowcount
    # Only the records; the backup files themselves are pruned by count (core/backup.py).
    deleted += session.execute(
        delete(Backup).where(
            Backup.started_at < now - timedelta(days=settings.backup_history_retention_days)
        )
    ).rowcount
    return deleted


class Maintenance:
    """Runs rollups on every call and retention once per local day.

    Retention also guards against a wall clock that jumps far ahead while the
    server runs (a bad NTP answer, an RTC set wrong). The rules above protect
    raw rows and 5-minute rollups, but daily rollups, status history, the audit
    trail, tasks and backup records have no coarser copy: deleted against a
    clock that is D days ahead, D days of them are gone for good. So retention
    never runs ahead of the time that really passed since this process first
    ran: the wall time it saw then plus the monotonic time since, which no
    change of the system clock moves. A clock that jumped ahead is logged as
    an error and data simply stays longer until the server restarts.
    """

    def __init__(
        self, settings: Settings, *, monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        self._settings = settings
        self._retention_day: date | None = None
        self._monotonic = monotonic
        # (wall clock, monotonic clock) at the first run.
        self._anchor: tuple[datetime, float] | None = None

    def _retention_now(self, now: datetime) -> datetime:
        """`now`, or the time that really passed when the clock ran further."""
        elapsed = self._monotonic()
        if self._anchor is None:
            self._anchor = (now, elapsed)
            return now
        wall, start = self._anchor
        trusted = wall + timedelta(seconds=elapsed - start)
        if now - trusted <= CLOCK_JUMP_TOLERANCE:
            return now
        log.error(
            "the system clock (%s) is %s ahead of the time that has passed since the server "
            "started; data is expired as of %s instead. Check the clock (timedatectl) and "
            "restart the server once it is right.",
            now.isoformat(),
            now - trusted,
            trusted.isoformat(),
        )
        return trusted

    def run(self, session_factory, now: datetime | None = None) -> MaintenanceResult:
        settings = self._settings
        now = now or utcnow()
        tz = settings.tz
        # Raw rows can land up to one flush late; one more interval of margin
        # covers a flush that was retried.
        lag = timedelta(seconds=2 * settings.flush_interval_s + 30)
        today = now.astimezone(tz).date()
        retention_now = self._retention_now(now) if self._retention_day != today else now
        with session_factory.begin() as session:
            # Everything before this is final, with or without data in it.
            final_until = _floor_5m(now - lag)
            drop_premature(session, final_until, tz)
            session.flush()
            five = rollup_5m(session, final_until)
            # Daily rollups must see this tick's 5-minute rows.
            session.flush()
            daily = rollup_1d(session, final_until, tz)
            session.flush()
            deleted = 0
            if self._retention_day != today:
                deleted = apply_retention(session, retention_now, settings)
        # Only after the commit, so a failed run retries retention next tick.
        if self._retention_day != today:
            self._retention_day = today
        if five or daily or deleted:
            log.info("rollups: %d 5m, %d daily; %d expired rows deleted", five, daily, deleted)
        return MaintenanceResult(five, daily, deleted)


async def maintenance_loop(state) -> None:
    maintenance = Maintenance(state.settings)
    if not state.settings.rollup_on_start:
        await asyncio.sleep(state.settings.rollup_interval_s)
    while True:
        try:
            await asyncio.to_thread(maintenance.run, state.session_factory)
        except Exception:
            log.exception("rollup/retention run failed")
        await asyncio.sleep(state.settings.rollup_interval_s)
