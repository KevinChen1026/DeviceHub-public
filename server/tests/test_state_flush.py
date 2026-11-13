from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import ApiToken, Device, DeviceStatus
from conftest import bearer, heartbeat_body, make_settings

URL = "/api/agent/heartbeat"


def test_heartbeat_is_not_written_until_flush(client, admin):
    device_id = admin.add_device("LAPTOP")
    token = admin.issue_token(device_id)
    client.post(URL, json=heartbeat_body(), headers=bearer(token))
    state = client.app.state

    with state.session_factory() as session:
        assert session.get(DeviceStatus, device_id) is None

    assert state.store.flush(state.session_factory) == 1

    with state.session_factory() as session:
        status = session.get(DeviceStatus, device_id)
        assert status.last_seen_at is not None
        assert status.last_seen_at.tzinfo is not None
        assert status.agent_version == "0.1.0"
        assert session.get(Device, device_id).hostname == "TEST-HOST"
        assert session.scalar(select(ApiToken)).last_used_at is not None


def test_flush_writes_nothing_when_nothing_changed(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP"))
    client.post(URL, json=heartbeat_body(), headers=bearer(token))
    state = client.app.state

    assert state.store.flush(state.session_factory) == 1
    assert state.store.flush(state.session_factory) == 0


def test_last_seen_survives_a_restart(tmp_path):
    settings = make_settings(tmp_path)

    with TestClient(create_app(settings)) as first:
        factory = first.app.state.session_factory
        with factory.begin() as session:
            session.add(Device(name="LAPTOP", device_type="laptop"))
        from conftest import Admin

        token = Admin(first).issue_token(1)
        first.post(URL, json=heartbeat_body(), headers=bearer(token))
        # Leaving the context shuts the app down, which flushes pending state.

    with TestClient(create_app(settings)) as second:
        device = second.get("/api/devices").json()["devices"][0]

    assert device["last_seen_at"] is not None
    assert device["agent_version"] == "0.1.0"
    # Metrics are memory-only for now, so they are gone until the next heartbeat.
    assert device["cpu_percent"] is None
