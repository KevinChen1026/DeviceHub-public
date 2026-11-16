"""Status across a restart (P2-2) and while a device is disabled (P2-3)."""

import asyncio
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.monitor import run_checks
from app.core.timeutil import utcnow
from app.main import create_app
from conftest import Admin, bearer, full_settings, heartbeat_body, make_settings

HEARTBEAT_URL = "/api/agent/heartbeat"
SETTINGS_URL = "/api/settings/devices"
WRITE = {"X-DeviceHub-Request": "1"}


def history(client, device_id: int) -> list[tuple[str, str, str]]:
    changes = client.get(f"/api/devices/{device_id}/status-history").json()["changes"]
    return [(c["from_status"], c["to_status"], c["reason"]) for c in reversed(changes)]


def detail(client, device_id: int) -> dict:
    return client.get(f"/api/devices/{device_id}").json()


def tick(client, now=None) -> int:
    async def unreachable(_host, _port, _timeout):
        return False

    return asyncio.run(run_checks(client.app.state, probe=unreachable, now=now))


# ---------- restart (P2-2) ----------


@pytest.fixture
def restarted(tmp_path, monkeypatch):
    """A laptop that was online, then a server that was down for ten minutes."""
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        admin = Admin(first)
        device_id = admin.add_device("LAPTOP")
        token = admin.issue_token(device_id)
        first.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
        assert detail(first, device_id)["status"] == "online"

    later = utcnow() + timedelta(minutes=10)
    # The dashboard reads the clock too; heartbeats keep the real one.
    monkeypatch.setattr("app.api.devices.utcnow", lambda: later)
    with TestClient(create_app(settings)) as second:
        second.device_id, second.token, second.later = device_id, token, later
        yield second


def test_agent_that_resumes_after_a_restart_leaves_no_offline_pair(restarted):
    client, device_id = restarted, restarted.device_id

    assert tick(client, restarted.later) == 0
    # Ten minutes without a heartbeat, but the server was not looking: no verdict.
    shown = detail(client, device_id)
    assert (shown["status"], shown["status_reason"], shown["agent_status"]) == (
        "unknown",
        "no_data",
        "unknown",
    )

    # The agent resumes. (Its heartbeat is stamped with the real clock.)
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(restarted.token))
    assert tick(client) == 0

    assert client.app.state.store.get(device_id).overall_status == "online"
    assert history(client, device_id) == [("unknown", "online", "all_ok")]


def test_agent_that_stays_silent_is_offline_once_the_grace_period_ends(restarted):
    client, device_id = restarted, restarted.device_id
    store = client.app.state.store
    assert tick(client, restarted.later) == 0

    store._clock = lambda: time.monotonic() + client.app.state.settings.agent_timeout_s
    assert tick(client, restarted.later) == 1

    shown = detail(client, device_id)
    assert (shown["status"], shown["status_reason"]) == ("offline", "no_heartbeat")
    assert history(client, device_id) == [
        ("unknown", "online", "all_ok"),
        ("online", "offline", "no_heartbeat"),
    ]


# ---------- disabled devices (P2-3) ----------


def _laptop(**overrides) -> dict:
    body = {
        "name": "LAPTOP",
        "device_type": "laptop",
        "network_location": "remote",
        "tailscale_address": "laptop.tail1234.ts.net",
        "enabled": True,
    }
    body.update(overrides)
    return body


def test_disabling_moves_the_status_to_unknown_and_reenabling_starts_clean(client, admin):
    device_id = client.post(SETTINGS_URL, json=_laptop(), headers=WRITE).json()["id"]
    token = admin.issue_token(device_id)
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
    assert detail(client, device_id)["status"] == "online"

    client.put(
        f"{SETTINGS_URL}/{device_id}", json=full_settings(_laptop(enabled=False)), headers=WRITE
    )

    shown = detail(client, device_id)
    assert (shown["status"], shown["status_reason"], shown["agent_status"]) == (
        "unknown",
        "disabled",
        "unknown",
    )
    assert shown["cpu_percent"] is None
    assert history(client, device_id)[-1] == ("online", "unknown", "disabled")
    # Later ticks leave it alone.
    assert tick(client, utcnow() + timedelta(minutes=5)) == 0

    client.put(
        f"{SETTINGS_URL}/{device_id}", json=full_settings(_laptop(enabled=True)), headers=WRITE
    )
    # The last heartbeat is minutes old: that is not held against a device that
    # was not being monitored.
    assert tick(client, utcnow() + timedelta(minutes=5)) == 0
    shown = detail(client, device_id)
    assert (shown["status"], shown["status_reason"]) == ("unknown", "no_data")

    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
    assert detail(client, device_id)["status"] == "online"
    assert history(client, device_id) == [
        ("unknown", "online", "all_ok"),
        ("online", "unknown", "disabled"),
        ("unknown", "online", "all_ok"),
    ]


def test_device_disabled_outside_the_dashboard_is_noticed_by_the_monitor(client, admin):
    device_id = admin.add_device("LAPTOP")
    token = admin.issue_token(device_id)
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
    from app.models import Device

    with client.app.state.session_factory.begin() as session:
        session.get(Device, device_id).enabled = False  # as the CLI would

    # Shown as disabled at once, recorded on the next tick, and only once.
    assert detail(client, device_id)["status_reason"] == "disabled"
    assert tick(client) == 1
    assert tick(client) == 0
    assert history(client, device_id)[-1] == ("online", "unknown", "disabled")


def test_disabled_state_survives_a_restart(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        device_id = first.post(SETTINGS_URL, json=_laptop(), headers=WRITE).json()["id"]
        token = Admin(first).issue_token(device_id)
        first.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
        first.put(
            f"{SETTINGS_URL}/{device_id}", json=full_settings(_laptop(enabled=False)), headers=WRITE
        )

    with TestClient(create_app(settings)) as second:
        assert tick(second) == 0
        second.put(
            f"{SETTINGS_URL}/{device_id}", json=full_settings(_laptop(enabled=True)), headers=WRITE
        )
        second.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
        assert history(second, device_id) == [
            ("unknown", "online", "all_ok"),
            ("online", "unknown", "disabled"),
            ("unknown", "online", "all_ok"),
        ]
