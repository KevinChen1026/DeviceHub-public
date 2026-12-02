"""A device this server put to sleep or shut down (P2-9 of the 2026-12 review).

The power task knows it turned the device off. The status must say offline at
once, not "partial" while the monitor's probe verdict (about 45 s) and the agent
timeout (90 s) catch up, and coming back must not go through "partial" either:
one transition each way.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from power_fakes import desktop, finished, shutdown, sleep

from app.core import status as st
from app.core.monitor import run_checks
from app.core.state import MonitoredDevice, StateStore
from conftest import Admin, bearer, heartbeat_body
from devicehub_shared import Heartbeat

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TIMEOUT = 90  # agent_timeout_s
FAILURES = 3  # offline_after_failures
HB = Heartbeat.model_validate(heartbeat_body(metrics=None))


class Clock:
    """The store's monotonic clock and the wall clock, moved together."""

    def __init__(self) -> None:
        self.mono = 0.0
        self.now = T0

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(clock) -> StateStore:
    return StateStore(clock=lambda: clock.mono)


def tick(store, clock, reachable: bool, advance: float = 15) -> int:
    clock.advance(advance)
    return store.apply_checks([MonitoredDevice(1, True, reachable)], clock.now, TIMEOUT, FAILURES)


def heartbeat(store, clock) -> bool:
    return store.record_heartbeat(1, 1, HB, clock.now)


def history(store) -> list[tuple[str, str, str]]:
    return [(t.from_status, t.to_status, t.reason) for t in store._transitions]


def status(store) -> tuple[str, str]:
    live = store.get(1)
    return live.overall_status, live.status_reason


ONLINE = ("unknown", "online", "all_ok")
WENT_OFF = ("online", "offline", "powered_off")
CAME_BACK = ("offline", "online", "all_ok")


@pytest.fixture
def turned_off(store, clock) -> StateStore:
    """An online desktop that a power task has just seen go offline."""
    tick(store, clock, True, advance=0)
    heartbeat(store, clock)
    assert status(store) == ("online", "all_ok")
    clock.advance(5)
    assert store.mark_powered_off(1, clock.now)
    return store


def test_turned_off_is_offline_at_once_and_stays_so(turned_off, clock):
    assert status(turned_off) == ("offline", "powered_off")
    # Probes fail and the agent times out: neither is news.
    for _ in range(10):
        assert tick(turned_off, clock, False) == 0
    assert turned_off.get(1).agent_status == st.AGENT_TIMEOUT
    assert history(turned_off) == [ONLINE, WENT_OFF]


def test_waking_with_the_probe_first_goes_straight_back_online(turned_off, clock):
    for _ in range(10):
        tick(turned_off, clock, False)
    # sshd answers before the agent has reported: not "agent silent".
    assert tick(turned_off, clock, True) == 0
    assert status(turned_off) == ("offline", "powered_off")
    clock.advance(3)
    assert heartbeat(turned_off, clock)
    assert status(turned_off) == ("online", "all_ok")
    assert history(turned_off) == [ONLINE, WENT_OFF, CAME_BACK]


def test_waking_with_the_heartbeat_first_goes_straight_back_online(turned_off, clock):
    for _ in range(10):
        tick(turned_off, clock, False)
    # The agent reports before the next probe: not "probe failed".
    assert not heartbeat(turned_off, clock)
    assert status(turned_off) == ("offline", "powered_off")
    assert tick(turned_off, clock, True) == 1
    assert status(turned_off) == ("online", "all_ok")
    assert history(turned_off) == [ONLINE, WENT_OFF, CAME_BACK]


def test_a_heartbeat_from_a_device_still_shutting_down_does_not_bring_it_back(turned_off, clock):
    # Not known whether Windows' agent can still report once sshd has stopped;
    # if it does, a heartbeat alone must not undo the verdict.
    clock.advance(1)
    assert not heartbeat(turned_off, clock)
    for _ in range(12):
        assert tick(turned_off, clock, False) == 0
    assert status(turned_off) == ("offline", "powered_off")
    assert history(turned_off) == [ONLINE, WENT_OFF]


def test_a_probe_that_answers_without_an_agent_ends_as_agent_silent(turned_off, clock):
    for _ in range(10):
        tick(turned_off, clock, False)
    tick(turned_off, clock, True)
    # Given an agent timeout to report, as after a restart.
    for _ in range(5):
        assert tick(turned_off, clock, True) == 0
    assert status(turned_off) == ("offline", "powered_off")
    assert tick(turned_off, clock, True) == 1
    assert status(turned_off) == ("partial", "agent_silent")


def test_an_agent_that_reports_without_the_probe_ends_as_probe_failed(turned_off, clock):
    for _ in range(10):
        tick(turned_off, clock, False)
    changes = 0
    for _ in range(8):
        heartbeat(turned_off, clock)
        changes += tick(turned_off, clock, False)
    assert changes == 1
    assert status(turned_off) == ("partial", "probe_failed")


def test_a_probe_that_answered_before_the_device_went_does_not_count(store, clock):
    tick(store, clock, True, advance=0)
    heartbeat(store, clock)
    # A monitor tick reads the device and probes it (still up)...
    switches = store.switch_marks()
    # ...the power task sees it go...
    assert store.mark_powered_off(1, clock.now)
    # ...then the tick's result arrives.
    assert store.apply_checks([MonitoredDevice(1, True, True)], clock.now, 90, 3, switches) == 0
    assert status(store) == ("offline", "powered_off")
    assert store.get(1).probe_back_at is None


def test_disabling_forgets_that_it_was_turned_off(turned_off, clock):
    assert turned_off.mark_disabled([1], clock.now) == 1
    assert not turned_off.get(1).powered_off
    turned_off.mark_enabled(1)
    heartbeat(turned_off, clock)
    assert status(turned_off) == ("online", "all_ok")


def test_turned_off_survives_a_restart(client, admin, clock):
    device_id = admin.add_device("DESKTOP", "desktop")
    store = client.app.state.store
    factory = client.app.state.session_factory
    store.record_heartbeat(device_id, 1, HB, clock.now)
    assert store.mark_powered_off(device_id, clock.now)
    store.flush(factory)

    restarted = StateStore(clock=lambda: clock.mono)
    restarted.load(factory)
    live = restarted.get(device_id)
    assert (live.overall_status, live.status_reason) == ("offline", "powered_off")
    assert live.powered_off and not live.awaiting_heartbeat
    # Shown as it is, not "no data yet".
    shown = restarted.shown(device_id, clock.now, TIMEOUT)
    assert (shown.overall_status, shown.status_reason) == ("offline", "powered_off")
    clock.advance(10 * 60)
    checks = [MonitoredDevice(device_id, True, False)]
    assert restarted.apply_checks(checks, clock.now, TIMEOUT, FAILURES) == 0


def test_the_matrix_puts_powered_off_first():
    for network in (st.NET_OK, st.NET_FAIL, None):
        for agent in (st.AGENT_OK, st.AGENT_TIMEOUT, st.AGENT_UNKNOWN):
            assert st.evaluate(network, agent, True, powered_off=True) == (
                st.OFFLINE,
                st.REASON_POWERED_OFF,
            )


# ---------- through the API ----------


def _online_desktop(client) -> int:
    device_id = desktop(client)
    token = Admin(client).issue_token(device_id)
    client.post("/api/agent/heartbeat", json=heartbeat_body(), headers=bearer(token))
    asyncio.run(run_checks(client.app.state, probe=client.network.probe))
    assert client.get(f"/api/devices/{device_id}").json()["status"] == "online"
    return device_id


@pytest.mark.parametrize("action", [sleep, shutdown])
def test_a_successful_sleep_or_shutdown_shows_the_device_offline(power_client, action):
    device_id = _online_desktop(power_client)

    task = finished(power_client, action(power_client, device_id).json()["id"])
    assert (task["status"], task["success_reason"]) == ("succeeded", "probe_offline")

    shown = power_client.get(f"/api/devices/{device_id}").json()
    assert (shown["status"], shown["status_reason"]) == ("offline", "powered_off")
    changes = power_client.get(f"/api/devices/{device_id}/status-history").json()["changes"]
    assert [(c["from_status"], c["to_status"], c["reason"]) for c in reversed(changes)] == [
        ONLINE,
        WENT_OFF,
    ]
    # The monitor's next ticks (probe failing) add nothing.
    for _ in range(4):
        asyncio.run(run_checks(power_client.app.state, probe=power_client.network.probe))
    shown = power_client.get(f"/api/devices/{device_id}").json()
    assert (shown["status"], shown["status_reason"]) == ("offline", "powered_off")


def test_a_device_already_off_is_not_marked(power_client):
    device_id = _online_desktop(power_client)
    power_client.network.up = False

    task = finished(power_client, sleep(power_client, device_id).json()["id"])
    assert task["success_reason"] == "already_offline"
    assert not power_client.app.state.store.get(device_id).powered_off
