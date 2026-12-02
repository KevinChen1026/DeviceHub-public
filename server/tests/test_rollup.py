import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.history import local_midnight
from app.core.rollup import Maintenance, apply_retention
from app.models import BUCKET_1D, BUCKET_5M, Metric, MetricRollup, StatusHistory, Task

TZ = ZoneInfo("Asia/Taipei")
GiB = 1024**3


def local(*args) -> datetime:
    return datetime(*args, tzinfo=TZ).astimezone(UTC)


@pytest.fixture
def device_id(admin):
    return admin.add_device("DESKTOP", "desktop")


def make_maintenance(client) -> Maintenance:
    # The test app flushes hourly so flushes never fire mid-test; rollups wait
    # two flush intervals, so use the real default here.
    return Maintenance(client.app.state.settings.model_copy(update={"flush_interval_s": 60}))


@pytest.fixture
def maintenance(client):
    return make_maintenance(client)


def add_raw(client, device_id, at, cpu, count=4, net_rx=None):
    with client.app.state.session_factory.begin() as session:
        session.add(
            Metric(
                device_id=device_id,
                collected_at=at,
                sample_count=count,
                cpu_percent=cpu,
                ram_used_bytes=4 * GiB,
                ram_total_bytes=16 * GiB,
                net_rx_bps=net_rx,
            )
        )


def add_rollup(client, device_id, bucket, start, avg, count=20, metric="cpu"):
    with client.app.state.session_factory.begin() as session:
        session.add(
            MetricRollup(
                device_id=device_id,
                bucket=bucket,
                bucket_start=start,
                metric_name=metric,
                avg_value=avg,
                min_value=avg,
                max_value=avg,
                sample_count=count,
            )
        )


def rollups(client, bucket, metric="cpu") -> list[MetricRollup]:
    with client.app.state.session_factory() as session:
        return list(
            session.scalars(
                select(MetricRollup)
                .where(MetricRollup.bucket == bucket, MetricRollup.metric_name == metric)
                .order_by(MetricRollup.bucket_start)
            )
        )


def run(client, maintenance, now):
    return maintenance.run(client.app.state.session_factory, now=now)


def test_raw_rows_become_5_minute_rollups_once_the_bucket_is_final(client, device_id, maintenance):
    base = datetime(2026, 11, 10, 2, 0, tzinfo=UTC)
    add_raw(client, device_id, base + timedelta(seconds=30), 10, count=1, net_rx=100.0)
    add_raw(client, device_id, base + timedelta(seconds=90), 30, count=3)
    add_raw(client, device_id, base + timedelta(minutes=5, seconds=10), 50)

    # 02:08 minus the lag (2 flushes + 30 s) is 02:05:30: only 02:00 is final.
    assert run(client, maintenance, base + timedelta(minutes=8)).rollups_5m == 3
    (row,) = rollups(client, BUCKET_5M)
    assert row.bucket_start == base
    assert row.avg_value == pytest.approx(25)  # weighted by heartbeats: (10 + 3*30) / 4
    assert (row.min_value, row.max_value, row.sample_count) == (10, 30, 4)
    assert rollups(client, BUCKET_5M, "ram")[0].avg_value == pytest.approx(25)
    # Only one raw row had a network rate; the others are missing, not zero.
    (net,) = rollups(client, BUCKET_5M, "net_rx")
    assert (net.avg_value, net.sample_count) == (100, 1)

    assert run(client, maintenance, base + timedelta(minutes=8)).rollups_5m == 0
    # 02:05 is final at 02:10 plus the lag.
    run(client, maintenance, base + timedelta(minutes=12, seconds=31))
    assert [r.avg_value for r in rollups(client, BUCKET_5M)] == [pytest.approx(25), 50]


def test_a_bucket_without_raw_rows_gets_no_rollup(client, device_id, maintenance):
    base = datetime(2026, 11, 10, 2, 0, tzinfo=UTC)
    add_raw(client, device_id, base, 10)
    add_raw(client, device_id, base + timedelta(minutes=20), 20)

    run(client, maintenance, base + timedelta(minutes=30))

    assert [r.bucket_start for r in rollups(client, BUCKET_5M)] == [
        base,
        base + timedelta(minutes=20),
    ]


def test_finished_local_days_become_daily_rollups(client, device_id, maintenance):
    add_raw(client, device_id, local(2026, 11, 10, 0, 30), 10)
    add_raw(client, device_id, local(2026, 11, 10, 23, 50), 30, count=12)
    add_raw(client, device_id, local(2026, 11, 11, 1, 0), 90)

    # Right after midnight the last 5-minute buckets of the 10th are not final yet.
    assert run(client, maintenance, local(2026, 11, 11, 0, 1)).rollups_1d == 0
    run(client, maintenance, local(2026, 11, 11, 12, 0))

    (day,) = rollups(client, BUCKET_1D)
    assert day.bucket_start == local(2026, 11, 10)
    assert day.avg_value == pytest.approx((10 * 4 + 30 * 12) / 16)
    assert (day.min_value, day.max_value, day.sample_count) == (10, 30, 16)

    run(client, maintenance, local(2026, 11, 12, 0, 10))
    assert [r.bucket_start for r in rollups(client, BUCKET_1D)] == [
        local(2026, 11, 10),
        local(2026, 11, 11),
    ]


def test_retention_deletes_only_data_that_was_rolled_up(client, device_id):
    state = client.app.state
    settings = state.settings
    now = local(2026, 11, 14, 12, 0)
    old = now - timedelta(days=10)
    add_raw(client, device_id, old, 10)
    add_raw(client, device_id, now - timedelta(days=6), 20)

    # Nothing rolled up yet: the expired raw row must stay.
    with state.session_factory.begin() as session:
        assert apply_retention(session, now, settings) == 0

    make_maintenance(client).run(state.session_factory, now=now)

    with state.session_factory() as session:
        remaining = session.scalars(select(Metric.collected_at)).all()
    assert remaining == [now - timedelta(days=6)]
    assert rollups(client, BUCKET_5M)[0].bucket_start == old


def test_retention_limits_for_rollups_and_status_history(client, device_id):
    state = client.app.state
    now = local(2026, 11, 14, 12, 0)
    add_rollup(client, device_id, BUCKET_5M, now - timedelta(days=100), 1)
    add_rollup(client, device_id, BUCKET_5M, now - timedelta(days=80), 2)
    add_rollup(client, device_id, BUCKET_1D, local(2024, 11, 1), 3)
    add_rollup(client, device_id, BUCKET_1D, local(2026, 11, 13), 4)
    with state.session_factory.begin() as session:
        for days in (800, 10):
            session.add(
                StatusHistory(
                    device_id=device_id,
                    from_status="online",
                    to_status="offline",
                    changed_at=now - timedelta(days=days),
                )
            )
        assert apply_retention(session, now, state.settings) == 3

    assert [r.avg_value for r in rollups(client, BUCKET_5M)] == [2]
    assert [r.avg_value for r in rollups(client, BUCKET_1D)] == [4]


def test_retention_runs_once_per_local_day(client, device_id, maintenance):
    now = local(2026, 11, 14, 12, 0)
    add_rollup(client, device_id, BUCKET_1D, local(2026, 11, 13), 1)
    add_rollup(client, device_id, BUCKET_1D, now - timedelta(days=800), 2)
    assert run(client, maintenance, now).deleted == 1

    add_rollup(client, device_id, BUCKET_1D, now - timedelta(days=801), 3)
    assert run(client, maintenance, now + timedelta(hours=1)).deleted == 0
    assert run(client, maintenance, local(2026, 11, 15, 0, 5)).deleted == 1


@pytest.fixture
def fixed_now(monkeypatch):
    """The history endpoints read the clock themselves; pin it away from bucket edges."""
    now = local(2026, 11, 14, 12, 3)
    monkeypatch.setattr("app.api.devices.utcnow", lambda: now)
    return now


def test_30_day_history_reads_5_minute_rollups(client, device_id, fixed_now):
    two_days_ago = fixed_now - timedelta(days=2)
    add_rollup(client, device_id, BUCKET_5M, two_days_ago, 40)
    add_rollup(client, device_id, BUCKET_5M, two_days_ago + timedelta(minutes=5), 60)

    body = client.get(f"/api/devices/{device_id}/metrics?metric=cpu&range=30d").json()

    assert body["bucket_s"] == 6 * 3600
    assert 120 <= len(body["points"]) <= 121
    filled = [p for p in body["points"] if p["avg"] is not None]
    assert [p["avg"] for p in filled] == [50]
    # Buckets start on local 00/06/12/18 o'clock.
    starts = {datetime.fromisoformat(p["t"]).astimezone(TZ).hour for p in body["points"]}
    assert starts <= {0, 6, 12, 18}


def test_90_day_history_has_one_point_per_local_day(client, device_id, fixed_now):
    today = fixed_now.astimezone(TZ).date()
    add_rollup(client, device_id, BUCKET_1D, local_midnight(today - timedelta(days=1), TZ), 33)

    body = client.get(f"/api/devices/{device_id}/metrics?metric=cpu&range=90d").json()

    points = body["points"]
    assert body["bucket_s"] == 86400 and len(points) == 90
    assert points[-2]["avg"] == 33
    # Today is not rolled up until it is over.
    assert points[-1]["avg"] is None
    assert datetime.fromisoformat(points[-1]["t"]) == local_midnight(today, TZ)


# A clock that was ahead leaves rollups dated in the future (module docstring).


def raw_times(client) -> list[datetime]:
    with client.app.state.session_factory() as session:
        return list(session.scalars(select(Metric.collected_at).order_by(Metric.collected_at)))


def test_future_5m_rollup_does_not_stall_rollups_or_let_retention_delete_raw_rows(
    client, device_id, maintenance, caplog
):
    now = local(2026, 11, 14, 12, 0)
    old = now - timedelta(days=10)
    add_raw(client, device_id, old, 10)
    add_raw(client, device_id, now - timedelta(hours=1), 20)
    # The clock was two hours ahead for a while and a rollup got written.
    add_rollup(client, device_id, BUCKET_5M, now + timedelta(hours=2), 99)

    with caplog.at_level(logging.ERROR, logger="app.core.rollup"):
        run(client, maintenance, now)

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    # Both raw rows were rolled up (the old one before it was deleted).
    starts = [r.bucket_start for r in rollups(client, BUCKET_5M)]
    assert starts == [old, now - timedelta(hours=1)]
    assert raw_times(client) == [now - timedelta(hours=1)]


def test_retention_ignores_a_future_5m_rollup(client, device_id):
    state = client.app.state
    now = local(2026, 11, 14, 12, 0)
    add_raw(client, device_id, now - timedelta(days=10), 10)
    add_rollup(client, device_id, BUCKET_5M, now + timedelta(hours=2), 99)

    with state.session_factory.begin() as session:
        assert apply_retention(session, now, state.settings) == 0

    assert raw_times(client) == [now - timedelta(days=10)]


def test_future_daily_rollup_does_not_let_retention_delete_5m_rollups(
    client, device_id, maintenance, caplog
):
    now = local(2026, 11, 14, 12, 0)
    old = local(2026, 7, 1, 10, 0)  # more than 90 days ago
    add_rollup(client, device_id, BUCKET_5M, old, 10)
    add_rollup(client, device_id, BUCKET_1D, local(2026, 11, 20), 99)

    with caplog.at_level(logging.ERROR, logger="app.core.rollup"):
        run(client, maintenance, now)

    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 1
    # The old 5-minute row was rolled into its day before it was deleted.
    assert [r.bucket_start for r in rollups(client, BUCKET_1D)] == [local(2026, 7, 1)]
    assert rollups(client, BUCKET_1D)[0].avg_value == 10
    assert rollups(client, BUCKET_5M) == []


def test_retention_ignores_a_future_daily_rollup(client, device_id):
    state = client.app.state
    now = local(2026, 11, 14, 12, 0)
    add_rollup(client, device_id, BUCKET_5M, now - timedelta(days=100), 10)
    add_rollup(client, device_id, BUCKET_1D, local(2026, 11, 20), 99)

    with state.session_factory.begin() as session:
        assert apply_retention(session, now, state.settings) == 0

    assert len(rollups(client, BUCKET_5M)) == 1


def test_clock_ahead_then_corrected_loses_nothing_and_counts_nothing_twice(
    client, device_id, maintenance, caplog
):
    real = local(2026, 11, 14, 10, 0)
    ahead = real + timedelta(hours=2)
    add_raw(client, device_id, real - timedelta(minutes=20), 10, count=4)
    # While the clock was ahead, heartbeats were stamped with the wrong time.
    add_raw(client, device_id, ahead - timedelta(minutes=20), 70, count=2)
    run(client, maintenance, ahead)
    assert rollups(client, BUCKET_5M)[-1].bucket_start == ahead - timedelta(minutes=20)

    # Corrected: the premature rollup is dropped, nothing is lost, one error is logged.
    with caplog.at_level(logging.ERROR, logger="app.core.rollup"):
        run(client, maintenance, real)
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 1
    assert [r.bucket_start for r in rollups(client, BUCKET_5M)] == [real - timedelta(minutes=20)]
    assert len(raw_times(client)) == 2

    # Real heartbeats keep arriving and rollups continue in the real range.
    add_raw(client, device_id, real + timedelta(minutes=5), 30, count=4)
    run(client, maintenance, real + timedelta(minutes=20))
    assert [r.bucket_start for r in rollups(client, BUCKET_5M)] == [
        real - timedelta(minutes=20),
        real + timedelta(minutes=5),
    ]

    # Wall time passes the old future bucket: it is rolled up from raw, exactly once.
    caplog.clear()
    run(client, maintenance, ahead + timedelta(minutes=10))
    rows = rollups(client, BUCKET_5M)
    assert [r.bucket_start for r in rows] == [
        real - timedelta(minutes=20),
        real + timedelta(minutes=5),
        ahead - timedelta(minutes=20),
    ]
    assert [r.sample_count for r in rows] == [4, 4, 2]
    assert rows[-1].avg_value == 70
    assert not [r for r in caplog.records if r.levelno == logging.ERROR]


def test_clock_behind_then_corrected_rebuilds_without_double_counting(
    client, device_id, maintenance
):
    real = local(2026, 11, 14, 10, 0)
    add_raw(client, device_id, real - timedelta(minutes=30), 10, count=4)
    run(client, maintenance, real)
    # The clock fell back an hour: rollups after it look like the future.
    add_raw(client, device_id, real - timedelta(minutes=50), 50, count=2)
    run(client, maintenance, real - timedelta(minutes=45))
    run(client, maintenance, real + timedelta(hours=1))

    rows = rollups(client, BUCKET_5M)
    assert [(r.bucket_start, r.sample_count) for r in rows] == [
        (real - timedelta(minutes=50), 2),
        (real - timedelta(minutes=30), 4),
    ]


def test_normal_operation_is_quiet(client, device_id, maintenance, caplog):
    now = local(2026, 11, 14, 12, 0)
    add_raw(client, device_id, now - timedelta(minutes=30), 10)
    with caplog.at_level(logging.ERROR, logger="app.core.rollup"):
        run(client, maintenance, now)
        run(client, maintenance, now + timedelta(hours=1))
    assert not [r for r in caplog.records if r.levelno == logging.ERROR]


def test_finished_tasks_are_kept_a_year_and_unfinished_ones_always(client, device_id):
    state = client.app.state
    now = local(2026, 11, 14, 12, 0)
    with state.session_factory.begin() as session:
        for days, status in ((400, "succeeded"), (400, "running"), (300, "timeout")):
            session.add(
                Task(
                    device_id=device_id,
                    action="wol",
                    source="web",
                    requested_by="dev@example.com",
                    status=status,
                    requested_at=now - timedelta(days=days),
                )
            )
    with state.session_factory.begin() as session:
        assert apply_retention(session, now, state.settings) == 1
    with state.session_factory() as session:
        left = sorted(session.scalars(select(Task.status)).all())
    assert left == ["running", "timeout"]


# ---------- P3-22: a clock that jumps far ahead ----------


class Monotonic:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _add_final_tier(client, device_id, at) -> None:
    """One row of each kind that has no coarser copy to fall back on."""
    with client.app.state.session_factory.begin() as session:
        session.add(
            StatusHistory(
                device_id=device_id, from_status="online", to_status="offline", changed_at=at
            )
        )
        session.add(
            Task(
                device_id=device_id,
                action="wol",
                source="web",
                requested_by="dev@example.com",
                status="succeeded",
                requested_at=at,
            )
        )
    add_rollup(client, device_id, BUCKET_1D, at, 1)


def _final_tier_counts(client) -> tuple[int, int, int]:
    with client.app.state.session_factory() as session:
        return (
            len(session.scalars(select(StatusHistory)).all()),
            len(session.scalars(select(Task)).all()),
            len(
                session.scalars(select(MetricRollup).where(MetricRollup.bucket == BUCKET_1D)).all()
            ),
        )


def test_a_clock_that_jumps_far_ahead_does_not_expire_final_data(client, device_id, caplog):
    real = local(2026, 11, 14, 12, 0)
    # 300 days old: inside every retention period (tasks: 365 days).
    _add_final_tier(client, device_id, real - timedelta(days=300))
    monotonic = Monotonic()
    maintenance = Maintenance(
        client.app.state.settings.model_copy(update={"flush_interval_s": 60}), monotonic=monotonic
    )
    run(client, maintenance, real)
    assert _final_tier_counts(client) == (1, 1, 1)

    # The wall clock jumps 400 days in five minutes.
    monotonic.now += 300
    with caplog.at_level(logging.ERROR, logger="app.core.rollup"):
        run(client, maintenance, real + timedelta(days=400, minutes=5))

    assert _final_tier_counts(client) == (1, 1, 1)
    assert [r for r in caplog.records if r.levelno == logging.ERROR]


def test_time_that_really_passes_still_expires_data(client, device_id):
    real = local(2026, 11, 14, 12, 0)
    _add_final_tier(client, device_id, real - timedelta(days=300))
    monotonic = Monotonic()
    maintenance = Maintenance(
        client.app.state.settings.model_copy(update={"flush_interval_s": 60}), monotonic=monotonic
    )
    run(client, maintenance, real)

    # 100 days of uptime later, measured by both clocks: the task (365 days) goes.
    monotonic.now += 100 * 86400
    run(client, maintenance, real + timedelta(days=100))
    assert _final_tier_counts(client) == (1, 0, 1)


def test_a_restart_trusts_the_clock_it_starts_with(client, device_id):
    # Down for 100 days: a new process has nothing to compare with.
    real = local(2026, 11, 14, 12, 0)
    _add_final_tier(client, device_id, real - timedelta(days=300))
    restarted = Maintenance(
        client.app.state.settings.model_copy(update={"flush_interval_s": 60}),
        monotonic=Monotonic(),
    )
    run(client, restarted, real + timedelta(days=100))
    assert _final_tier_counts(client) == (1, 0, 1)
