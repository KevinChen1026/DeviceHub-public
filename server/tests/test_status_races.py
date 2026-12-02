"""Status edge cases from the 2026-12 review: a monitor tick that read a device
before it was switched (P3-16), the gap after a restart's grace period (P3-17),
a new device across a restart (P3-19), a device changed to a NAS or no longer
the server (P3-20), and the history a chart needs (P3-18)."""

import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.core.monitor import run_checks
from app.core.selfmon import SelfMonitor
from app.core.timeutil import utcnow
from app.main import create_app
from app.models import StatusHistory
from conftest import Admin, bearer, full_settings, heartbeat_body, make_settings
from devicehub_shared.collector import Collector

HEARTBEAT_URL = "/api/agent/heartbeat"
SETTINGS_URL = "/api/settings/devices"
WRITE = {"X-DeviceHub-Request": "1"}


def history(client, device_id: int) -> list[tuple[str, str, str]]:
    changes = client.get(f"/api/devices/{device_id}/status-history").json()["changes"]
    return [(c["from_status"], c["to_status"], c["reason"]) for c in reversed(changes)]


def detail(client, device_id: int) -> dict:
    return client.get(f"/api/devices/{device_id}").json()


def tick(client, probe=None, now=None) -> int:
    async def up(_host, _port, _timeout):
        return True

    return asyncio.run(run_checks(client.app.state, probe=probe or up, now=now))


def _laptop(**overrides) -> dict:
    body = {
        "name": "LAPTOP",
        "device_type": "laptop",
        "network_location": "home",
        "lan_ip": "192.168.0.50",
        "probe_port": 22,
        "enabled": True,
    }
    body.update(overrides)
    return body


def _put(client, device_id: int, body: dict) -> None:
    response = client.put(f"{SETTINGS_URL}/{device_id}", json=full_settings(body), headers=WRITE)
    assert response.status_code == 200, response.text


def _online_laptop(client, **overrides) -> tuple[int, str]:
    device_id = client.post(SETTINGS_URL, json=_laptop(**overrides), headers=WRITE).json()["id"]
    token = Admin(client).issue_token(device_id)
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
    tick(client)
    assert detail(client, device_id)["status"] == "online"
    return device_id, token


# ---------- switched while a tick probes (P3-16) ----------


def test_disabling_while_a_tick_probes_leaves_no_false_history(client):
    device_id, _ = _online_laptop(client)

    async def disable_meanwhile(_host, _port, _timeout):
        _put(client, device_id, _laptop(enabled=False))
        return True

    tick(client, disable_meanwhile)

    shown = detail(client, device_id)
    assert (shown["status"], shown["status_reason"]) == ("unknown", "disabled")
    assert history(client, device_id) == [
        ("unknown", "online", "all_ok"),
        ("online", "unknown", "disabled"),
    ]


def test_enabling_while_a_tick_probes_lets_the_next_heartbeat_through(client):
    device_id, token = _online_laptop(client)
    other, _ = _online_laptop(client, name="OTHER", lan_ip="192.168.0.51")
    _put(client, device_id, _laptop(enabled=False))

    # The tick reads LAPTOP as disabled; while it probes OTHER, LAPTOP is
    # switched back on.
    async def enable_meanwhile(_host, _port, _timeout):
        _put(client, device_id, _laptop(enabled=True))
        return True

    tick(client, enable_meanwhile)

    assert client.app.state.store.get(device_id).disabled is False
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
    assert detail(client, device_id)["status"] == "online"
    assert history(client, device_id)[-1] == ("unknown", "online", "all_ok")
    assert detail(client, other)["status"] == "online"


def test_a_tick_that_read_nothing_new_still_applies(client):
    device_id, _ = _online_laptop(client)
    _put(client, device_id, _laptop(enabled=False))
    # The change is older than the tick: nothing is skipped.
    _put(client, device_id, _laptop(enabled=True))
    tick(client)
    assert client.app.state.store.get(device_id).network_status == "ok"


# ---------- the end of the grace period after a restart (P3-17) ----------


def test_after_the_grace_period_a_device_is_shown_as_the_next_tick_will_find_it(
    tmp_path, monkeypatch
):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        admin = Admin(first)
        device_id = admin.add_device("LAPTOP")
        token = admin.issue_token(device_id)
        first.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))

    later = utcnow() + timedelta(minutes=10)
    monkeypatch.setattr("app.api.devices.utcnow", lambda: later)
    with TestClient(create_app(settings)) as second:
        store = second.app.state.store
        assert detail(second, device_id)["status"] == "unknown"

        # The grace period is over, the next tick has not run yet.
        timeout = second.app.state.settings.agent_timeout_s
        store._clock = lambda: time.monotonic() + timeout
        shown = detail(second, device_id)
        assert (shown["status"], shown["status_reason"], shown["agent_status"]) == (
            "offline",
            "no_heartbeat",
            "timeout",
        )
        # What the tick then records is the same.
        assert tick(second, now=later) == 1
        shown = detail(second, device_id)
        assert (shown["status"], shown["status_reason"]) == ("offline", "no_heartbeat")


# ---------- a new device across a restart (P3-19) ----------


def test_a_new_device_keeps_its_grace_period_across_a_restart(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        device_id = first.post(SETTINGS_URL, json=_laptop(), headers=WRITE).json()["id"]
        # Seen by the monitor, answering, but no agent installed yet.
        tick(first)
        assert detail(first, device_id)["status"] == "unknown"

    with TestClient(create_app(settings)) as second:
        assert second.app.state.store.get(device_id).awaiting_heartbeat
        assert tick(second) == 0
        shown = detail(second, device_id)
        assert (shown["status"], shown["status_reason"]) == ("unknown", "no_data")
        assert history(second, device_id) == []


# ---------- no agent any more (P3-20) ----------


def test_a_device_changed_to_a_nas_keeps_no_agent_status(client):
    device_id, _ = _online_laptop(client)
    _put(client, device_id, _laptop(device_type="nas"))

    tick(client, now=utcnow() + timedelta(minutes=5))

    assert detail(client, device_id)["agent_status"] == "unknown"


def test_a_self_report_collected_while_the_box_is_unticked_is_dropped(client):
    pi = {
        "name": "PI",
        "device_type": "raspberry_pi",
        "network_location": "home",
        "lan_ip": "192.168.0.10",
        "probe_port": 22,
        "is_server": True,
    }
    device_id = client.post(SETTINGS_URL, json=pi, headers=WRITE).json()["id"]
    monitor = SelfMonitor(client.app.state, Collector(__version__))
    looked_up = monitor._server_device_id

    def untick_meanwhile():
        found = looked_up()
        _put(client, device_id, {**pi, "is_server": False})
        return found

    monitor._server_device_id = untick_meanwhile
    monitor.tick()

    live = client.app.state.store.get(device_id)
    assert live is None or live.last_seen_at is None
    assert history(client, device_id) == []


# ---------- history from a chart's start (P3-18) ----------


def _add_changes(client, device_id: int, changes: list[tuple[datetime, str, str]]) -> None:
    with client.app.state.session_factory.begin() as session:
        for at, before, after in changes:
            session.add(
                StatusHistory(
                    device_id=device_id,
                    from_status=before,
                    to_status=after,
                    reason="unreachable" if after == "offline" else "all_ok",
                    changed_at=at,
                )
            )


def test_history_since_a_time_has_every_change_after_it_and_the_one_before(client, admin):
    device_id = admin.add_device("LAPTOP")
    start = datetime(2026, 11, 1, tzinfo=UTC)
    # Offline before the range starts, then more changes than any limit.
    changes = [(start - timedelta(days=2), "online", "offline")]
    for n in range(600):
        at = start + timedelta(hours=n)
        changes.append((at + timedelta(minutes=1), "offline", "online"))
        changes.append((at + timedelta(minutes=30), "online", "offline"))
    _add_changes(client, device_id, changes)

    since = start.isoformat()
    body = client.get(
        f"/api/devices/{device_id}/status-history", params={"since": since, "limit": 5}
    ).json()
    got = body["changes"]
    assert len(got) == 1201
    # Newest first; the last one is the status in effect at `since`.
    assert got[-1]["to_status"] == "offline"
    assert datetime.fromisoformat(got[-1]["changed_at"]) < start
    assert all(datetime.fromisoformat(c["changed_at"]) > start for c in got[:-1])

    # Without `since`: the newest `limit`, as before.
    newest = client.get(f"/api/devices/{device_id}/status-history?limit=5").json()["changes"]
    assert newest == got[:5]


def test_history_since_counts_a_change_exactly_at_the_start_as_before_it(client, admin):
    device_id = admin.add_device("LAPTOP")
    start = datetime(2026, 11, 1, tzinfo=UTC)
    _add_changes(client, device_id, [(start, "online", "offline")])
    got = client.get(
        f"/api/devices/{device_id}/status-history", params={"since": start.isoformat()}
    ).json()["changes"]
    assert [(c["from_status"], c["to_status"]) for c in got] == [("online", "offline")]


@pytest.mark.parametrize("since", ["yesterday", "2026-13-01T00:00:00Z"])
def test_history_since_must_be_a_time(client, admin, since):
    device_id = admin.add_device("LAPTOP")
    response = client.get(f"/api/devices/{device_id}/status-history", params={"since": since})
    assert response.status_code == 422
