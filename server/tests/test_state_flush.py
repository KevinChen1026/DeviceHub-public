import threading
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import state as state_module
from app.core.timeutil import utcnow
from app.main import create_app
from app.models import ApiToken, Device, DeviceStatus
from conftest import Admin, bearer, heartbeat_body, make_settings
from devicehub_shared import Heartbeat

URL = "/api/agent/heartbeat"


def test_first_heartbeat_is_written_at_once_as_a_status_change(client, admin):
    device_id = admin.add_device("LAPTOP")
    token = admin.issue_token(device_id)

    client.post(URL, json=heartbeat_body(), headers=bearer(token))

    with client.app.state.session_factory() as session:
        status = session.get(DeviceStatus, device_id)
        assert status.overall_status == "online"
        assert status.last_seen_at.tzinfo is not None
        assert status.agent_version == "0.1.0"
        assert session.get(Device, device_id).hostname == "TEST-HOST"
        assert session.scalar(select(ApiToken)).last_used_at is not None


def test_later_heartbeats_are_not_written_until_flush(client, admin):
    device_id = admin.add_device("LAPTOP")
    token = admin.issue_token(device_id)
    state = client.app.state
    client.post(URL, json=heartbeat_body(), headers=bearer(token))
    with state.session_factory() as session:
        first_seen = session.get(DeviceStatus, device_id).last_seen_at

    client.post(URL, json=heartbeat_body(), headers=bearer(token))

    with state.session_factory() as session:
        assert session.get(DeviceStatus, device_id).last_seen_at == first_seen
    assert state.store.flush(state.session_factory) == 1
    with state.session_factory() as session:
        assert session.get(DeviceStatus, device_id).last_seen_at > first_seen
    assert state.store.flush(state.session_factory) == 0


def test_last_seen_survives_a_restart(tmp_path):
    settings = make_settings(tmp_path)

    with TestClient(create_app(settings)) as first:
        admin = Admin(first)
        token = admin.issue_token(admin.add_device("LAPTOP"))
        first.post(URL, json=heartbeat_body(), headers=bearer(token))
        first.post(URL, json=heartbeat_body(), headers=bearer(token))
        # Leaving the context shuts the app down, which flushes pending state.

    with TestClient(create_app(settings)) as second:
        device = second.get("/api/devices").json()["devices"][0]

    assert device["last_seen_at"] is not None
    assert device["agent_version"] == "0.1.0"
    assert device["status"] == "online"
    # Live metrics come from heartbeats only; history is in the metrics table.
    assert device["cpu_percent"] is None


def test_two_flushes_at_once_never_leave_the_older_snapshot_in_the_database(
    client, admin, monkeypatch
):
    state = client.app.state
    store, factory = state.store, state.session_factory
    device_id = admin.add_device("LAPTOP")
    heartbeat = Heartbeat.model_validate(heartbeat_body())
    older = utcnow()
    newer = older + timedelta(seconds=15)

    in_write, release = threading.Event(), threading.Event()
    real_write = state_module._write

    def slow_first_write(session_factory, batch):
        if not in_write.is_set():
            in_write.set()
            assert release.wait(5)
        return real_write(session_factory, batch)

    monkeypatch.setattr(state_module, "_write", slow_first_write)

    store.record_heartbeat(device_id, 1, heartbeat, older)
    first = threading.Thread(target=store.flush, args=(factory,))
    first.start()
    assert in_write.wait(5)
    # The first flush holds the older snapshot; a newer heartbeat and a second
    # flush (a status change's "flush now") come in meanwhile.
    store.record_heartbeat(device_id, 1, heartbeat, newer)
    second = threading.Thread(target=store.flush, args=(factory,))
    second.start()
    second.join(0.3)
    assert second.is_alive(), "the second flush must wait for the first"
    release.set()
    first.join(5)
    second.join(5)

    with factory() as session:
        assert session.get(DeviceStatus, device_id).last_seen_at == newer
