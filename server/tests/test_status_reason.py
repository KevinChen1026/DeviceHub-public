"""A change of reason alone is recorded in the status history too."""

import asyncio
from datetime import timedelta

from fastapi.testclient import TestClient

from app.core import status as st
from app.core.monitor import run_checks
from app.core.state import MonitoredDevice, StateStore
from app.core.timeutil import utcnow
from app.main import create_app
from conftest import Admin, bearer, heartbeat_body, make_settings

HEARTBEAT_URL = "/api/agent/heartbeat"


def history(client, device_id: int) -> list[tuple[str, str, str]]:
    changes = client.get(f"/api/devices/{device_id}/status-history").json()["changes"]
    return [(c["from_status"], c["to_status"], c["reason"]) for c in reversed(changes)]


def tick(client, now) -> int:
    async def unreachable(_host, _port, _timeout):
        return False

    return asyncio.run(run_checks(client.app.state, probe=unreachable, now=now))


def _home_laptop(admin: Admin) -> int:
    return admin.add_device("LAPTOP", network_location="home", lan_ip="192.0.2.10", probe_port=22)


def test_offline_reason_change_is_written_with_the_same_status(client, admin):
    device_id = _home_laptop(admin)
    token = admin.issue_token(device_id)
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
    later = utcnow() + timedelta(minutes=5)

    # The heartbeat is overdue; one failed probe is not a verdict on the network yet.
    assert tick(client, later) == 1
    assert history(client, device_id)[-1] == ("online", "offline", "no_heartbeat")
    status_since = client.app.state.store.get(device_id).status_changed_at

    # Enough failed probes: nothing answers at all. Still offline, new reason.
    assert tick(client, later) == 0
    assert tick(client, later) == 1
    assert history(client, device_id) == [
        ("unknown", "online", "all_ok"),
        ("online", "offline", "no_heartbeat"),
        ("offline", "offline", "unreachable"),
    ]
    detail = client.get(f"/api/devices/{device_id}").json()
    assert (detail["status"], detail["status_reason"]) == ("offline", "unreachable")
    # "Since" follows the status, not the reason.
    assert client.app.state.store.get(device_id).status_changed_at == status_since

    # Nothing changes on later ticks: no repeated rows.
    assert tick(client, later) == 0
    assert len(history(client, device_id)) == 3


def test_status_since_after_a_restart_ignores_reason_only_rows(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        admin = Admin(first)
        device_id = _home_laptop(admin)
        token = admin.issue_token(device_id)
        first.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
        later = utcnow() + timedelta(minutes=5)
        tick(first, later)
        went_offline = first.app.state.store.get(device_id).status_changed_at
        tick(first, later + timedelta(minutes=1))
        tick(first, later + timedelta(minutes=2))
        assert history(first, device_id)[-1] == ("offline", "offline", "unreachable")

    with TestClient(create_app(settings)) as second:
        live = second.app.state.store.get(device_id)
        assert (live.overall_status, live.status_reason) == ("offline", "unreachable")
        assert live.status_changed_at == went_offline


def test_partial_reason_change_is_a_transition():
    store = StateStore()
    now = utcnow()
    store.apply_checks([MonitoredDevice(1, True, True)], now, 90, 1)
    # Reachable and reporting, then reachable but the agent is silent.
    store._devices[1].last_seen_at = now
    store._devices[1].awaiting_heartbeat = False
    store.apply_checks([MonitoredDevice(1, True, False)], now, 90, 1)
    assert store.get(1).status_reason == st.REASON_PROBE_FAILED
    assert store.apply_checks([MonitoredDevice(1, True, True)], now + timedelta(minutes=5), 90, 1)
    live = store.get(1)
    assert (live.overall_status, live.status_reason) == (st.PARTIAL, st.REASON_AGENT_SILENT)
    last = store._transitions[-1]
    assert (last.from_status, last.to_status, last.reason) == (
        st.PARTIAL,
        st.PARTIAL,
        st.REASON_AGENT_SILENT,
    )


def test_disabling_a_device_with_no_data_yet_records_the_reason():
    store = StateStore()
    now = utcnow()
    # Seen by the monitor, still waiting for its first heartbeat: unknown, no data.
    store.apply_checks([MonitoredDevice(1, True, None)], now, 90, 3)
    assert store.get(1).status_reason == st.REASON_NO_DATA
    assert store.mark_disabled([1], now) == 1
    last = store._transitions[-1]
    assert (last.from_status, last.to_status, last.reason) == (
        st.UNKNOWN,
        st.UNKNOWN,
        st.REASON_DISABLED,
    )
    # Disabling again changes nothing.
    assert store.mark_disabled([1], now) == 0


def test_a_device_created_disabled_gets_no_history_row():
    store = StateStore()
    assert store.mark_disabled([7], utcnow()) == 0
    assert store._transitions == []
    assert store.get(7).status_reason == st.REASON_DISABLED


def test_grace_period_writes_no_reason_row():
    clock = [0.0]
    store = StateStore(clock=lambda: clock[0])
    now = utcnow()
    store.apply_checks([MonitoredDevice(1, True, None)], now, 90, 3)
    # Long past any heartbeat, but still inside the grace period: held as is.
    assert (
        store.apply_checks([MonitoredDevice(1, True, None)], now + timedelta(hours=1), 90, 3) == 0
    )
    assert store._transitions == []
