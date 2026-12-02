"""A heartbeat that cannot be stored, or a device deleted at the wrong moment,
must not keep other devices' data out of the database or come back to life."""

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core import state as state_module
from app.core.monitor import run_checks
from app.core.state import MonitoredDevice, StateStore
from app.models import ApiToken, Device, DeviceStatus, Metric, StatusHistory
from conftest import bearer, heartbeat_body
from devicehub_shared import Heartbeat, Metrics

URL = "/api/agent/heartbeat"
WRITE = {"X-DeviceHub-Request": "1"}
GiB = 1024**3
T0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def _heartbeat(metrics: Metrics | None = None) -> Heartbeat:
    return Heartbeat.model_validate(
        heartbeat_body(metrics=None) | {"collected_at": T0.isoformat()}
    ).model_copy(update={"metrics": metrics})


def _metrics(cpu: float = 10.0, ram: int = 4 * GiB) -> Metrics:
    return Metrics(cpu_percent=cpu, ram_used_bytes=ram, ram_total_bytes=16 * GiB)


def _poison() -> Metrics:
    # What an old server accepted: valid to the model then, not storable in SQLite.
    return Metrics.model_construct(
        cpu_percent=10.0, ram_used_bytes=2**70, ram_total_bytes=2**70, disks=None
    )


def _rows(session_factory, model, device_id):
    with session_factory() as session:
        query = select(model).where(model.device_id == device_id)
        if model is not DeviceStatus:
            query = query.order_by(model.id)
        return list(session.scalars(query))


class Flaky:
    """A session factory whose begin() fails while `failures` is not empty.

    Each entry is an exception to raise, None to let that call through, or a
    callable that returns one of those.
    """

    def __init__(self, real, *failures: Exception) -> None:
        self._real = real
        self.failures = list(failures)
        self.calls = 0

    def begin(self):
        self.calls += 1
        if self.failures:
            failure = self.failures.pop(0)
            if callable(failure):
                failure = failure()
            if failure is not None:
                raise failure
        return self._real.begin()

    def __call__(self):
        return self._real()


def _locked() -> OperationalError:
    return OperationalError("UPDATE", {}, sqlite3.OperationalError("database is locked"))


@pytest.fixture
def factory(client):
    return client.app.state.session_factory


@pytest.fixture
def two(admin):
    return admin.add_device("A"), admin.add_device("B")


# ---------- the protocol rejects what SQLite cannot store ----------


@pytest.mark.parametrize(
    "field, raw",
    [
        ("ram_used_bytes", str(2**70)),
        ("ram_total_bytes", str(2**63)),
        ("cpu_percent", "NaN"),
        ("cpu_percent", "Infinity"),
        ("net_rx_bps", "Infinity"),
        ("net_tx_bps", "-Infinity"),
        ("cpu_temp_c", "NaN"),
        ("disk_write_bps", "1e300"),
    ],
)
def test_out_of_range_heartbeat_is_a_422_not_a_500(client, admin, field, raw):
    device_id = admin.add_device("LAPTOP")
    token = admin.issue_token(device_id)
    # json= cannot send NaN or a 2**70 literal portably: write the body by hand.
    body = heartbeat_body()
    body["metrics"][field] = "__RAW__"
    import json

    text = json.dumps(body).replace('"__RAW__"', raw)

    response = client.post(
        URL, content=text, headers={**bearer(token), "Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == field
    assert client.app.state.store.get(device_id) is None


def test_out_of_range_disk_size_is_rejected(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP"))
    body = heartbeat_body()
    body["metrics"]["disks"] = [{"mount": "C:\\", "used_bytes": 2**64, "total_bytes": 2**64}]
    assert client.post(URL, json=body, headers=bearer(token)).status_code == 422


# ---------- one device's bad data does not block the others ----------


def test_poison_window_is_dropped_and_other_devices_still_flush(factory, two, caplog):
    a, b = two
    store = StateStore()
    store.record_self_report(a, _heartbeat(_poison()), T0)
    store.record_heartbeat(b, 1, _heartbeat(_metrics(cpu=30)), T0)

    with caplog.at_level(logging.ERROR, logger="app.core.state"):
        assert store.flush(factory) == 1

    (row,) = _rows(factory, Metric, b)
    assert row.cpu_percent == 30
    assert _rows(factory, DeviceStatus, b)[0].overall_status == "online"
    assert _rows(factory, StatusHistory, b)
    assert _rows(factory, Metric, a) == []
    assert [r for r in caplog.records if r.levelno == logging.ERROR and f"device {a}" in r.message]

    # Gone for good: later data for the same device is written normally.
    store.record_self_report(a, _heartbeat(_metrics(cpu=50)), T0 + timedelta(seconds=15))
    store.flush(factory)
    (row,) = _rows(factory, Metric, a)
    assert row.cpu_percent == 50 and row.sample_count == 1


def test_transient_failure_keeps_everything_for_the_next_flush(factory, two):
    a, b = two
    store = StateStore()
    store.record_self_report(a, _heartbeat(_metrics(cpu=10)), T0)
    store.record_heartbeat(b, 1, _heartbeat(_metrics(cpu=20)), T0)

    with pytest.raises(OperationalError):
        store.flush(Flaky(factory, _locked()))
    store.record_heartbeat(b, 1, _heartbeat(_metrics(cpu=40)), T0 + timedelta(seconds=15))
    assert store.flush(factory) == 2

    assert [r.cpu_percent for r in _rows(factory, Metric, a)] == [10]
    (row,) = _rows(factory, Metric, b)
    assert row.sample_count == 2 and row.cpu_percent == pytest.approx(30)
    assert len(_rows(factory, StatusHistory, a)) == 1
    assert len(_rows(factory, StatusHistory, b)) == 1


def test_transient_failure_while_retrying_device_by_device_keeps_the_rest(factory, two):
    a, b = two
    store = StateStore()
    store.record_self_report(a, _heartbeat(_poison()), T0)
    store.record_heartbeat(b, 1, _heartbeat(_metrics(cpu=20)), T0)

    # The batch fails on A's row, A alone fails again and is dropped, then the
    # database is locked when B's turn comes.
    with pytest.raises(OperationalError):
        store.flush(Flaky(factory, None, None, _locked()))
    assert _rows(factory, Metric, b) == []

    assert store.flush(factory) == 1
    assert [r.cpu_percent for r in _rows(factory, Metric, b)] == [20]
    assert _rows(factory, Metric, a) == []


def test_a_failed_retry_puts_the_rest_back_in_its_order(factory, two):
    # P3-55: the batch fails on its data, then the database is locked on the
    # first device's turn. Everything goes back in the order it happened, not
    # device by device in reverse.
    a, b = two
    store = StateStore()
    store.record_heartbeat(a, 1, _heartbeat(), T0)  # A: unknown -> online
    store.record_heartbeat(b, 1, _heartbeat(), T0)  # B: unknown -> online
    store.mark_disabled([a], T0 + timedelta(seconds=1))  # A: online -> unknown
    bad = IntegrityError("INSERT", {}, sqlite3.IntegrityError("constraint failed"))

    with pytest.raises(OperationalError):
        store.flush(Flaky(factory, bad, _locked()))
    assert [(t.device_id, t.to_status) for t in store._transitions] == [
        (a, "online"),
        (b, "online"),
        (a, "unknown"),
    ]

    store.flush(factory)
    with factory() as session:
        rows = session.scalars(select(StatusHistory).order_by(StatusHistory.id)).all()
    assert [(r.device_id, r.to_status) for r in rows] == [
        (a, "online"),
        (b, "online"),
        (a, "unknown"),
    ]


def test_a_failed_flush_keeps_a_tokens_last_use_unless_a_newer_one_came(factory, admin):
    # P3-55: the put-back of token uses had no test.
    device_id = admin.add_device("LAPTOP")
    admin.issue_token(device_id)
    with factory() as session:
        token_id = session.scalar(select(ApiToken.id))
    store = StateStore()
    store.record_heartbeat(device_id, token_id, _heartbeat(), T0)

    with pytest.raises(OperationalError):
        store.flush(Flaky(factory, _locked()))
    assert store.token_last_used() == {token_id: T0}

    newer = T0 + timedelta(seconds=15)

    def locked_while_used_again():
        store.record_heartbeat(device_id, token_id, _heartbeat(), newer)
        return _locked()

    with pytest.raises(OperationalError):
        store.flush(Flaky(factory, locked_while_used_again))
    # The older use put back does not overwrite the newer one.
    assert store.token_last_used() == {token_id: newer}

    store.flush(factory)
    with factory() as session:
        assert session.get(ApiToken, token_id).last_used_at == newer
    assert store.token_last_used() == {}


# ---------- caps on what piles up while flushes fail ----------


def test_window_keeps_only_the_newest_samples(factory, two, monkeypatch, caplog):
    monkeypatch.setattr(state_module, "MAX_WINDOW_SAMPLES", 3)
    a, _ = two
    store = StateStore()

    def record(n: int) -> None:
        store.record_self_report(a, _heartbeat(_metrics(cpu=n * 10)), T0 + timedelta(seconds=n))

    for n in range(4):  # 0 is dropped right away
        record(n)

    def locked_while_more_arrive():
        record(4)
        record(5)
        return _locked()

    # The window put back after the failure meets the newer one: 10..50, too many.
    with pytest.raises(OperationalError):
        store.flush(Flaky(factory, locked_while_more_arrive))
    caplog.clear()
    store.flush(factory)

    (row,) = _rows(factory, Metric, a)
    assert row.sample_count == 3
    assert row.cpu_percent == pytest.approx(40)  # 30, 40, 50
    # One line for the samples dropped since the previous attempt, not one each.
    (dropped,) = [r for r in caplog.records if "dropped the oldest" in r.message]
    assert dropped.args == (2, 0)


def test_pending_transitions_keep_only_the_newest(factory, admin, monkeypatch):
    monkeypatch.setattr(state_module, "MAX_PENDING_TRANSITIONS", 2)
    device_id = admin.add_device("NAS", "nas")
    store = StateStore()
    # Agentless and probed: every probe result flips the status.
    for n, reachable in enumerate([True, False, True, False]):
        store.apply_checks(
            [MonitoredDevice(device_id, expects_agent=False, reachable=reachable)],
            T0 + timedelta(minutes=n),
            agent_timeout_s=60,
            offline_after_failures=1,
        )

    store.flush(factory)

    history = _rows(factory, StatusHistory, device_id)
    assert [(h.from_status, h.to_status) for h in history] == [
        ("offline", "online"),
        ("online", "offline"),
    ]


# ---------- a deleted device stays deleted ----------


def _delete(client, device_id: int, name: str) -> None:
    response = client.delete(
        f"/api/settings/devices/{device_id}", params={"confirm_name": name}, headers=WRITE
    )
    assert response.status_code == 204


def test_monitor_tick_under_way_does_not_bring_a_deleted_device_back(client, admin):
    device_id = admin.add_device("NAS", "nas", lan_ip="192.0.2.10", probe_port=5000)
    state = client.app.state

    async def probe(host, port, timeout):
        # The user deletes the device while it is being probed.
        _delete(client, device_id, "NAS")
        return False

    asyncio.run(run_checks(state, probe=probe, now=T0))

    assert state.store.get(device_id) is None
    state.store.flush(state.session_factory)
    assert _rows(state.session_factory, StatusHistory, device_id) == []


def test_late_heartbeat_does_not_bring_a_deleted_device_back(client, admin):
    device_id = admin.add_device("LAPTOP")
    token = admin.issue_token(device_id)
    assert client.post(URL, json=heartbeat_body(), headers=bearer(token)).status_code == 200
    _delete(client, device_id, "LAPTOP")
    store = client.app.state.store

    # Authenticated just before the delete, recorded just after.
    assert not store.record_heartbeat(device_id, 1, _heartbeat(_metrics()), T0)
    assert not store.record_self_report(device_id, _heartbeat(_metrics()), T0)

    assert store.get(device_id) is None
    assert store.token_last_used() == {}


def test_a_reused_id_is_monitored_again(factory, admin):
    device_id = admin.add_device("OLD")
    store = StateStore()
    store.record_self_report(device_id, _heartbeat(_metrics()), T0)
    store.flush(factory)
    with factory.begin() as session:
        session.delete(session.get(Device, device_id))
    store.forget(device_id)
    assert not store.record_self_report(device_id, _heartbeat(_metrics()), T0)

    # Without AUTOINCREMENT SQLite may hand the id out again.
    assert admin.add_device("NEW", id=device_id) == device_id
    store.flush(factory)

    assert store.record_self_report(device_id, _heartbeat(_metrics()), T0) is True
    assert store.get(device_id) is not None


def test_device_deleted_before_flush_is_skipped_and_forgotten(factory, two):
    a, b = two
    store = StateStore()
    store.record_self_report(a, _heartbeat(_metrics()), T0)
    store.record_heartbeat(b, 1, _heartbeat(_metrics()), T0)
    with factory.begin() as session:
        session.delete(session.get(Device, a))

    assert store.flush(factory) == 1

    assert store.get(a) is None
    assert store.get(b) is not None
    assert len(_rows(factory, Metric, b)) == 1


def test_device_deleted_while_its_rows_are_written(client, factory, two):
    """The row was there when looked up, gone by the INSERT: a foreign key error."""
    a, b = two
    store = StateStore()
    store.record_self_report(a, _heartbeat(_metrics()), T0)
    store.record_heartbeat(b, 1, _heartbeat(_metrics()), T0)
    db_path = client.app.state.settings.db_path

    @event.listens_for(factory, "before_flush", once=True)
    def delete_a(session, context, instances):
        other = sqlite3.connect(db_path)
        try:
            other.execute("PRAGMA foreign_keys=ON")
            other.execute("DELETE FROM devices WHERE id = ?", (a,))
            other.commit()
        finally:
            other.close()

    store.flush(factory)

    assert store.get(a) is None
    assert len(_rows(factory, Metric, b)) == 1
    assert _rows(factory, DeviceStatus, b)
    with factory() as session:
        assert session.get(Device, a) is None
