import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.core.history import Sample, bucketize
from app.core.timeutil import utcnow
from app.main import create_app
from app.models import Metric
from conftest import Admin, bearer, heartbeat_body, make_settings

URL = "/api/agent/heartbeat"
GiB = 1024**3


def _metrics(cpu: float, ram_gib: int = 4, **extra) -> dict:
    return {
        "cpu_percent": cpu,
        "ram_used_bytes": ram_gib * GiB,
        "ram_total_bytes": 16 * GiB,
        **extra,
    }


def _rows(client) -> list[Metric]:
    with client.app.state.session_factory() as session:
        return list(session.scalars(select(Metric).order_by(Metric.id)))


def _flush(client) -> None:
    state = client.app.state
    state.store.flush(state.session_factory)


@pytest.fixture
def agent(client, admin):
    device_id = admin.add_device("DESKTOP", "desktop")
    token = admin.issue_token(device_id)

    def send(**metrics):
        response = client.post(
            URL, json=heartbeat_body(metrics=_metrics(**metrics)), headers=bearer(token)
        )
        assert response.status_code == 200

    send.device_id = device_id
    return send


def test_heartbeats_in_a_window_become_one_averaged_row(client, agent):
    # The first heartbeat changes the status and is flushed at once with its sample.
    agent(cpu=90)
    agent(cpu=10, ram_gib=2, net_rx_bps=100.0)
    agent(cpu=20, ram_gib=4)
    agent(cpu=30, ram_gib=6, net_rx_bps=300.0)
    _flush(client)

    first, row = _rows(client)
    assert first.sample_count == 1 and first.cpu_percent == 90
    assert row.sample_count == 3
    assert row.cpu_percent == pytest.approx(20)
    assert row.ram_used_bytes == 4 * GiB
    assert row.ram_total_bytes == 16 * GiB
    # Averaged over the samples that had a rate, not counted as zero.
    assert row.net_rx_bps == pytest.approx(200)
    assert row.net_tx_bps is None
    assert row.extra is None


def test_a_window_without_heartbeats_writes_no_row(client, agent):
    agent(cpu=10)
    count = len(_rows(client))
    _flush(client)
    _flush(client)
    assert len(_rows(client)) == count


def test_old_agents_without_the_new_fields_are_accepted(client, agent):
    agent(cpu=10)
    (row,) = _rows(client)
    assert row.net_rx_bps is None and row.extra is None


def test_samples_survive_a_failed_flush(client, agent):
    agent(cpu=10)
    agent(cpu=50)
    state = client.app.state

    class Broken:
        def begin(self):
            # What SQLite reports for a full disk: the database is unavailable,
            # the data is fine, so it is kept for the next attempt.
            raise OperationalError(
                "INSERT", {}, sqlite3.OperationalError("database or disk is full")
            )

    with pytest.raises(OperationalError):
        state.store.flush(Broken())
    agent(cpu=70)
    _flush(client)

    row = _rows(client)[-1]
    assert row.sample_count == 2
    assert row.cpu_percent == pytest.approx(60)


DISKS = [{"mount": "C:\\", "used_bytes": 300 * GiB, "total_bytes": 1000 * GiB}]


def test_disks_are_stored_and_served(client, agent):
    assert client.get(f"/api/devices/{agent.device_id}/disks").json()["disks"] is None

    agent(cpu=10, disks=DISKS)
    agent(cpu=10)
    _flush(client)

    first, second = _rows(client)
    assert first.extra == {"disks": DISKS}
    assert second.extra is None
    body = client.get(f"/api/devices/{agent.device_id}/disks").json()
    assert body["disks"] == DISKS
    assert body["collected_at"] is not None


def test_disks_are_read_back_after_a_restart(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        admin = Admin(first)
        device_id = admin.add_device("DESKTOP", "desktop")
        token = admin.issue_token(device_id)
        first.post(
            URL, json=heartbeat_body(metrics=_metrics(10, disks=DISKS)), headers=bearer(token)
        )
        first.post(URL, json=heartbeat_body(metrics=_metrics(10)), headers=bearer(token))

    with TestClient(create_app(settings)) as second:
        body = second.get(f"/api/devices/{device_id}/disks").json()
    assert body["disks"] == DISKS


def _add_rows(client, device_id: int, rows: list[tuple[datetime, float]]) -> None:
    with client.app.state.session_factory.begin() as session:
        for at, cpu in rows:
            session.add(
                Metric(
                    device_id=device_id,
                    collected_at=at,
                    sample_count=4,
                    cpu_percent=cpu,
                    ram_used_bytes=8 * GiB,
                    ram_total_bytes=16 * GiB,
                )
            )


def test_history_buckets_values_and_leaves_gaps_empty(client, admin):
    device_id = admin.add_device("DESKTOP", "desktop")
    now = utcnow()
    # Two rows inside one 2-minute bucket (buckets are aligned to the clock).
    ts = int((now - timedelta(minutes=50)).timestamp())
    in_bucket = datetime.fromtimestamp(ts - ts % 120 + 10, UTC)
    _add_rows(
        client,
        device_id,
        [
            (in_bucket, 10),
            (in_bucket + timedelta(seconds=30), 30),
            (now - timedelta(minutes=5), 80),
            (now - timedelta(hours=2), 99),  # outside the range
        ],
    )

    body = client.get(f"/api/devices/{device_id}/metrics?metric=cpu&range=1h").json()

    assert body["unit"] == "percent" and body["bucket_s"] == 120
    points = body["points"]
    assert 30 <= len(points) <= 31
    filled = [p for p in points if p["avg"] is not None]
    assert [p["avg"] for p in filled] == [pytest.approx(20), pytest.approx(80)]
    assert filled[0]["min"] == 10 and filled[0]["max"] == 30
    # Everything else is a gap, never a zero.
    assert all(p["min"] is None and p["max"] is None for p in points if p["avg"] is None)
    assert len(filled) == 2


def test_ram_history_is_a_percentage(client, admin):
    device_id = admin.add_device("DESKTOP", "desktop")
    _add_rows(client, device_id, [(utcnow() - timedelta(minutes=10), 5)])

    body = client.get(f"/api/devices/{device_id}/metrics?metric=ram&range=24h").json()

    assert body["bucket_s"] == 300
    assert [p["avg"] for p in body["points"] if p["avg"] is not None] == [50]


@pytest.mark.parametrize("query", ["metric=gpu", "range=2y"])
def test_unknown_metric_or_range_is_rejected(client, admin, query):
    device_id = admin.add_device("DESKTOP", "desktop")
    assert client.get(f"/api/devices/{device_id}/metrics?{query}").status_code == 422


@pytest.mark.parametrize("path", ["metrics", "disks"])
def test_unknown_device_is_404(client, path):
    assert client.get(f"/api/devices/999/{path}").status_code == 404


def test_bucketize_skips_out_of_range_samples_and_weights_averages():
    start = datetime(2026, 11, 14, tzinfo=UTC)

    def at(seconds: int) -> datetime:
        return start + timedelta(seconds=seconds)

    def raw(seconds: int, value: float, weight: int = 4) -> Sample:
        return Sample(at(seconds), value, value, value, weight)

    edges = [at(0), at(60), at(120)]
    points = bucketize(
        [raw(-1, 50), raw(0, 10, weight=1), raw(30, 40, weight=3), raw(120, 70), raw(121, 99)],
        edges,
    )

    assert [(p.t, p.avg, p.min, p.max) for p in points] == [
        (at(0), pytest.approx(32.5), 10, 40),
        # A sample exactly at the end belongs to the last bucket.
        (at(60), 70, 70, 70),
    ]
