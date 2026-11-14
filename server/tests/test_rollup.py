from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.history import local_midnight
from app.core.rollup import Maintenance, apply_retention
from app.core.timeutil import utcnow
from app.models import BUCKET_1D, BUCKET_5M, Metric, MetricRollup, StatusHistory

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


def test_30_day_history_reads_5_minute_rollups(client, device_id):
    two_days_ago = utcnow() - timedelta(days=2)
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


def test_90_day_history_has_one_point_per_local_day(client, device_id):
    today = utcnow().astimezone(TZ).date()
    add_rollup(client, device_id, BUCKET_1D, local_midnight(today - timedelta(days=1), TZ), 33)

    body = client.get(f"/api/devices/{device_id}/metrics?metric=cpu&range=90d").json()

    points = body["points"]
    assert body["bucket_s"] == 86400 and len(points) == 90
    assert points[-2]["avg"] == 33
    # Today is not rolled up until it is over.
    assert points[-1]["avg"] is None
    assert datetime.fromisoformat(points[-1]["t"]) == local_midnight(today, TZ)
