"""The server monitoring its own device (plan 10.2)."""

import asyncio
from datetime import timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import __version__, cli
from app.core.monitor import run_checks
from app.core.rollup import Maintenance
from app.core.selfmon import SelfMonitor
from app.core.timeutil import utcnow
from app.models import ApiToken, AuditLog, Device, DeviceStatus, Metric, MetricRollup
from conftest import full_settings
from devicehub_shared import PROTOCOL_VERSION
from devicehub_shared.collector import Collector

SETTINGS_URL = "/api/settings/devices"
WRITE = {"X-DeviceHub-Request": "1"}


def _pi(**overrides) -> dict:
    body = {
        "name": "PI",
        "device_type": "raspberry_pi",
        "network_location": "home",
        "lan_ip": "192.168.0.10",
        "probe_port": 22,
        "is_server": True,
    }
    body.update(overrides)
    return body


class _Sensors:
    """Scripted temperature and write rate, one pair per reading."""

    def __init__(self, *readings: tuple[float | None, float | None]) -> None:
        self._readings = iter(readings)
        self.reads = 0

    def __call__(self) -> dict[str, float | None]:
        self.reads += 1
        temp, write = next(self._readings, (None, None))
        return {"cpu_temp_c": temp, "disk_write_bps": write}


def _monitor(client, *readings) -> SelfMonitor:
    collector = Collector(__version__, extra_metrics=_Sensors(*readings))
    return SelfMonitor(client.app.state, collector)


def _device(client, name: str = "PI") -> dict:
    return next(d for d in client.get("/api/devices").json()["devices"] if d["name"] == name)


def _flush(client) -> None:
    client.app.state.store.flush(client.app.state.session_factory)


# ---------- collection ----------


def test_nothing_is_collected_until_a_device_is_flagged(client, admin):
    admin.add_device("DESKTOP", "desktop")
    sensors = _Sensors()
    monitor = SelfMonitor(client.app.state, Collector(__version__, extra_metrics=sensors))

    assert monitor.tick() is None
    assert sensors.reads == 0
    assert _device(client, "DESKTOP")["status"] == "unknown"


def test_a_disabled_server_device_is_not_collected(client, admin):
    admin.add_device("PI", "raspberry_pi", enabled=False, is_server=True)
    assert _monitor(client).tick() is None


def test_the_server_device_is_online_without_agent_token_or_probe(client, admin):
    device_id = admin.add_device(
        "PI", "raspberry_pi", lan_ip="192.168.0.10", probe_port=22, is_server=True
    )
    monitor = _monitor(client, (None, None), (51.5, 2048.0))

    # The first report only starts the measurement windows.
    assert monitor.tick() == device_id
    pi = _device(client)
    assert (pi["status"], pi["agent_status"], pi["is_server"]) == ("online", "ok", True)
    assert pi["cpu_percent"] is None
    # It has a probe port, but the server does not probe itself.
    assert pi["network_status"] is None
    assert pi["agent_version"] == __version__
    assert pi["hostname"]

    monitor.tick()
    pi = _device(client)
    assert 0 <= pi["cpu_percent"] <= 100
    assert pi["ram_total_bytes"] > 0
    assert (pi["cpu_temp_c"], pi["disk_write_bps"]) == (51.5, 2048.0)
    assert pi["system_disk"] is not None

    # The status change was written at once; no token was involved.
    with client.app.state.session_factory() as session:
        status = session.get(DeviceStatus, device_id)
        assert (status.overall_status, status.agent_version) == ("online", __version__)
        assert status.protocol_version == PROTOCOL_VERSION
        assert session.scalar(select(ApiToken)) is None
    assert client.app.state.store.token_last_used() == {}

    detail = client.get(f"/api/devices/{device_id}").json()
    assert detail["probe_target"] is None
    assert detail["expects_agent"] is True


def test_the_monitor_never_probes_the_server_device(client, admin):
    admin.add_device("PI", "raspberry_pi", lan_ip="192.168.0.10", probe_port=22, is_server=True)
    _monitor(client).tick()
    probed = []

    async def probe(host, port, _timeout):
        probed.append((host, port))
        return False

    for _ in range(4):
        asyncio.run(run_checks(client.app.state, probe=probe))

    assert probed == []
    assert _device(client)["status"] == "online"


def test_collection_that_stops_is_noticed(client, admin):
    admin.add_device("PI", "raspberry_pi", is_server=True)
    _monitor(client).tick()

    later = utcnow() + timedelta(seconds=300)
    asyncio.run(run_checks(client.app.state, now=later))

    pi = _device(client)
    assert (pi["status"], pi["status_reason"]) == ("offline", "no_heartbeat")


def test_a_nas_typed_server_still_reports(client, admin):
    # The type says "no agent", the flag says the server collects it itself.
    admin.add_device("BOX", "nas", is_server=True)
    _monitor(client).tick()
    asyncio.run(run_checks(client.app.state))
    box = _device(client, "BOX")
    assert (box["status"], box["expects_agent"]) == ("online", True)


def test_metrics_rows_average_the_new_columns(client, admin):
    device_id = admin.add_device("PI", "raspberry_pi", is_server=True)
    # Reading 1 primes; the write rate is missing once, like after a counter reset.
    monitor = _monitor(client, (None, None), (50.0, 1000.0), (54.0, None), (52.0, 3000.0))
    for _ in range(4):
        monitor.tick()
    _flush(client)

    with client.app.state.session_factory() as session:
        row = session.scalars(select(Metric)).one()
    assert row.device_id == device_id
    assert row.sample_count == 3
    assert row.cpu_temp_c == pytest.approx(52.0)
    assert row.disk_write_bps == pytest.approx(2000.0)  # None is skipped, not zero
    assert row.extra["disks"]


def test_agent_metrics_leave_the_new_columns_empty(client, admin):
    from conftest import bearer, heartbeat_body

    token = admin.issue_token(admin.add_device("LAPTOP"))
    client.post("/api/agent/heartbeat", json=heartbeat_body(), headers=bearer(token))
    _flush(client)

    with client.app.state.session_factory() as session:
        row = session.scalars(select(Metric)).one()
    assert (row.cpu_temp_c, row.disk_write_bps) == (None, None)
    laptop = _device(client, "LAPTOP")
    assert (laptop["cpu_temp_c"], laptop["disk_write_bps"], laptop["is_server"]) == (
        None,
        None,
        False,
    )


# ---------- history ----------


@pytest.mark.parametrize(
    ("metric", "unit", "expected"),
    [("cpu_temp", "celsius", 50.0), ("disk_write", "bytes_per_second", 4096.0)],
)
def test_history_serves_the_new_metrics(client, admin, metric, unit, expected):
    device_id = admin.add_device("PI", "raspberry_pi", is_server=True)
    monitor = _monitor(client, (None, None), (50.0, 4096.0))
    monitor.tick()
    monitor.tick()
    _flush(client)

    body = client.get(f"/api/devices/{device_id}/metrics?metric={metric}&range=1h").json()
    assert body["unit"] == unit
    assert [p["avg"] for p in body["points"] if p["avg"] is not None] == [expected]


def test_history_of_a_device_without_the_readings_is_all_gaps(client, admin):
    device_id = admin.add_device("LAPTOP")
    body = client.get(f"/api/devices/{device_id}/metrics?metric=cpu_temp&range=1h").json()
    assert body["points"] and all(p["avg"] is None for p in body["points"])
    assert client.get(f"/api/devices/{device_id}/metrics?metric=bogus").status_code == 422


def test_rollups_include_the_new_metrics(client, admin):
    device_id = admin.add_device("PI", "raspberry_pi", is_server=True)
    state = client.app.state
    start = utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    with state.session_factory.begin() as session:
        for minute, temp, write in ((0, 40.0, 1000.0), (1, 50.0, None), (2, 60.0, 3000.0)):
            session.add(
                Metric(
                    device_id=device_id,
                    collected_at=start + timedelta(minutes=minute),
                    sample_count=4,
                    cpu_percent=10.0,
                    ram_used_bytes=1,
                    ram_total_bytes=2,
                    cpu_temp_c=temp,
                    disk_write_bps=write,
                )
            )

    # A fixed clock: with the wall clock, the buckets above were not final yet
    # during the first minutes of each hour (the run waits out a flush delay).
    Maintenance(state.settings).run(state.session_factory, now=start + timedelta(hours=3))

    with state.session_factory() as session:
        rollups = {
            r.metric_name: r
            for r in session.scalars(select(MetricRollup).where(MetricRollup.bucket == "5m"))
        }
    assert {"cpu", "ram", "cpu_temp", "disk_write"} <= set(rollups)
    temp, write = rollups["cpu_temp"], rollups["disk_write"]
    assert (temp.avg_value, temp.min_value, temp.max_value) == (50.0, 40.0, 60.0)
    assert (write.avg_value, write.sample_count) == (2000.0, 8)
    # No network rates in those rows: no rollup, rather than a zero.
    assert "net_rx" not in rollups


# ---------- only one server ----------


def test_the_flag_is_saved_and_listed(client):
    created = client.post(SETTINGS_URL, json=_pi(), headers=WRITE)
    assert created.status_code == 201
    body = created.json()
    assert body["is_server"] is True
    assert body["takes_agent_token"] is False
    # Not probed, whatever port is set.
    assert body["probe_target"] is None

    plain = client.post(
        SETTINGS_URL,
        json=_pi(name="DESKTOP", device_type="desktop", is_server=False),
        headers=WRITE,
    ).json()
    assert (plain["is_server"], plain["takes_agent_token"]) == (False, True)

    with client.app.state.session_factory() as session:
        actions = [(a.action, a.detail) for a in session.scalars(select(AuditLog))]
    assert ("device_added", "raspberry_pi, home, DeviceHub 伺服器") in actions


def test_a_second_server_is_refused_until_the_first_is_unticked(client):
    first = client.post(SETTINGS_URL, json=_pi(), headers=WRITE).json()
    other = _pi(name="PI-2", lan_ip="192.168.0.11")

    refused = client.post(SETTINGS_URL, json=other, headers=WRITE)
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert "「PI」" in detail and "取消勾選" in detail
    assert len(client.get(SETTINGS_URL).json()["devices"]) == 1

    # Editing an existing device into a second server is refused the same way.
    second = client.post(SETTINGS_URL, json={**other, "is_server": False}, headers=WRITE).json()
    refused = client.put(f"{SETTINGS_URL}/{second['id']}", json=full_settings(other), headers=WRITE)
    assert refused.status_code == 409
    assert "「PI」" in refused.json()["detail"]

    # Saving the server itself again is not a conflict with itself.
    assert (
        client.put(
            f"{SETTINGS_URL}/{first['id']}", json=full_settings(_pi()), headers=WRITE
        ).status_code
        == 200
    )

    # Untick the first, then the second may take over.
    unticked = client.put(
        f"{SETTINGS_URL}/{first['id']}", json=full_settings(_pi(is_server=False)), headers=WRITE
    )
    assert unticked.status_code == 200
    moved = client.put(f"{SETTINGS_URL}/{second['id']}", json=full_settings(other), headers=WRITE)
    assert moved.status_code == 200 and moved.json()["is_server"] is True

    with client.app.state.session_factory() as session:
        details = [
            a.detail for a in session.scalars(select(AuditLog)) if a.action == "device_updated"
        ]
    assert details == ["DeviceHub 伺服器", "DeviceHub 伺服器"]


def test_the_database_refuses_a_second_server(client, admin):
    admin.add_device("PI", "raspberry_pi", is_server=True)
    with pytest.raises(IntegrityError, match="devices.is_server"):
        admin.add_device("PI-2", "raspberry_pi", is_server=True)
    # Any number of ordinary devices is fine.
    admin.add_device("A")
    admin.add_device("B")


def test_a_lost_race_for_the_flag_is_explained(client, admin, monkeypatch):
    # The other request committed between this one's check and its commit.
    from app.api import settings as settings_api

    admin.add_device("PI", "raspberry_pi", is_server=True)
    monkeypatch.setattr(settings_api, "_check_single_server", lambda *args: None)
    # So that the database's unique index is what catches the duplicate name.
    monkeypatch.setattr(settings_api, "_check_name", lambda *args: None)

    refused = client.post(SETTINGS_URL, json=_pi(name="PI-2"), headers=WRITE)
    assert refused.status_code == 409
    assert "只能有一台" in refused.json()["detail"]
    # A duplicate name still gets its own message.
    same_name = client.post(SETTINGS_URL, json=_pi(is_server=False), headers=WRITE)
    assert same_name.json()["detail"] == "已經有同名的設備"


# ---------- tokens ----------


def test_no_agent_token_for_the_server_device(client):
    device = client.post(SETTINGS_URL, json=_pi(), headers=WRITE).json()

    refused = client.post(f"{SETTINGS_URL}/{device['id']}/tokens", headers=WRITE)

    assert refused.status_code == 400
    assert "DeviceHub 伺服器" in refused.json()["detail"]
    assert client.get("/api/settings/tokens").json()["tokens"] == []


def test_the_cli_issues_no_token_for_the_server_device(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DEVICEHUB_DB_PATH", str(tmp_path / "cli.db"))
    assert (
        cli.main(
            [
                "add-device",
                "PI",
                "--type",
                "raspberry_pi",
                "--location",
                "home",
                "--lan-ip",
                "192.168.0.2",
            ]
        )
        == 0
    )
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'cli.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(sa.update(Device).values(is_server=True))
    engine.dispose()
    capsys.readouterr()

    assert cli.main(["issue-token", "PI"]) == 1
    # The same reason the 設定 page gives (core/auth.py `agent_refusal`).
    assert "DeviceHub 伺服器" in capsys.readouterr().err
