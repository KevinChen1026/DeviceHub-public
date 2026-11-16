import asyncio
import socket
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import status as st
from app.core.monitor import run_checks, tcp_probe
from app.core.timeutil import utcnow
from app.main import create_app
from app.models import StatusHistory
from conftest import Admin, bearer, heartbeat_body, make_settings

HEARTBEAT_URL = "/api/agent/heartbeat"


@pytest.mark.parametrize(
    ("network", "agent", "expected"),
    [
        (st.NET_OK, st.AGENT_OK, (st.ONLINE, st.REASON_ALL_OK)),
        (st.NET_OK, st.AGENT_TIMEOUT, (st.PARTIAL, st.REASON_AGENT_SILENT)),
        (st.NET_OK, st.AGENT_UNKNOWN, (st.PARTIAL, st.REASON_AGENT_SILENT)),
        (st.NET_FAIL, st.AGENT_OK, (st.PARTIAL, st.REASON_PROBE_FAILED)),
        (st.NET_FAIL, st.AGENT_TIMEOUT, (st.OFFLINE, st.REASON_UNREACHABLE)),
        (st.NET_FAIL, st.AGENT_UNKNOWN, (st.OFFLINE, st.REASON_UNREACHABLE)),
        (None, st.AGENT_OK, (st.ONLINE, st.REASON_ALL_OK)),
        (None, st.AGENT_TIMEOUT, (st.OFFLINE, st.REASON_NO_HEARTBEAT)),
        (None, st.AGENT_UNKNOWN, (st.UNKNOWN, st.REASON_NO_DATA)),
    ],
)
def test_matrix_for_devices_with_an_agent(network, agent, expected):
    assert st.evaluate(network, agent, expects_agent=True) == expected


@pytest.mark.parametrize(
    ("network", "expected"),
    [
        (st.NET_OK, (st.ONLINE, st.REASON_ALL_OK)),
        (st.NET_FAIL, (st.OFFLINE, st.REASON_UNREACHABLE)),
        (None, (st.UNKNOWN, st.REASON_NO_DATA)),
    ],
)
def test_matrix_for_devices_without_an_agent(network, expected):
    assert st.evaluate(network, st.AGENT_UNKNOWN, expects_agent=False) == expected


class Checks:
    """Runs monitor ticks against a scripted probe and a movable clock."""

    def __init__(self, client) -> None:
        self.state = client.app.state
        self.reachable = True
        self.now = utcnow()
        self.probed: list[tuple[str, int]] = []

    async def _probe(self, host: str, port: int, _timeout: float) -> bool:
        self.probed.append((host, port))
        return self.reachable

    def run(self, times: int = 1, advance_s: float = 15) -> int:
        changes = 0
        for _ in range(times):
            self.now += timedelta(seconds=advance_s)
            changes += asyncio.run(run_checks(self.state, probe=self._probe, now=self.now))
        return changes


TIMEOUT_S = 90
T0 = datetime(2026, 11, 16, 12, 0, 0)


@pytest.mark.parametrize(
    ("silent_for_s", "expected"),
    [
        (0, st.AGENT_OK),
        (89.9, st.AGENT_OK),
        (90, st.AGENT_OK),  # exactly the timeout still counts as reporting (<=)
        (90.001, st.AGENT_TIMEOUT),
        (90.1, st.AGENT_TIMEOUT),
        (3600, st.AGENT_TIMEOUT),
        # A heartbeat stamped slightly ahead of the server clock is not a timeout.
        (-5, st.AGENT_OK),
    ],
)
def test_agent_timeout_boundary(silent_for_s, expected):
    seen = T0 - timedelta(seconds=silent_for_s)
    assert st.agent_state(seen, T0, TIMEOUT_S) == expected


def test_agent_never_heard_from_is_unknown_not_timed_out():
    assert st.agent_state(None, T0, TIMEOUT_S) == st.AGENT_UNKNOWN


def test_agent_timeout_follows_the_configured_value():
    seen = T0 - timedelta(seconds=45)
    assert st.agent_state(seen, T0, 45) == st.AGENT_OK
    assert st.agent_state(seen, T0, 44.9) == st.AGENT_TIMEOUT


@pytest.fixture
def checks(client) -> Checks:
    return Checks(client)


def device(client, name: str) -> dict:
    return next(d for d in client.get("/api/devices").json()["devices"] if d["name"] == name)


def history(client, device_id: int) -> list[tuple[str, str, str]]:
    changes = client.get(f"/api/devices/{device_id}/status-history").json()["changes"]
    return [(c["from_status"], c["to_status"], c["reason"]) for c in reversed(changes)]


def test_desktop_goes_through_online_partial_offline(client, admin, checks):
    device_id = admin.add_device("DESKTOP", "desktop", lan_ip="192.168.1.20", probe_port=22)
    token = admin.issue_token(device_id)
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))

    checks.run()
    assert checks.probed == [("192.168.1.20", 22)]
    assert device(client, "DESKTOP")["status"] == "online"
    assert device(client, "DESKTOP")["network_status"] == "ok"

    # The agent goes quiet while the machine still answers on the probe port.
    checks.run(advance_s=120)
    desktop = device(client, "DESKTOP")
    assert (desktop["status"], desktop["status_reason"]) == ("partial", "agent_silent")
    assert desktop["agent_status"] == "timeout"

    checks.reachable = False
    checks.run(times=3)
    desktop = device(client, "DESKTOP")
    assert (desktop["status"], desktop["status_reason"]) == ("offline", "unreachable")
    assert desktop["status_since"] is not None

    assert history(client, device_id) == [
        ("unknown", "online", "all_ok"),
        ("online", "partial", "agent_silent"),
        ("partial", "offline", "unreachable"),
    ]


def test_a_few_failed_probes_do_not_change_the_status(client, admin, checks):
    device_id = admin.add_device(
        "NAS", "nas", tailscale_address="nas.example.ts.net", probe_port=5000
    )
    checks.run()
    assert device(client, "NAS")["status"] == "online"

    checks.reachable = False
    assert checks.run(times=2) == 0
    assert device(client, "NAS")["status"] == "online"

    checks.reachable = True
    checks.run()
    checks.reachable = False
    # The earlier failures no longer count: it takes three in a row again.
    assert checks.run(times=2) == 0
    assert checks.run() == 1
    assert device(client, "NAS")["status"] == "offline"
    assert history(client, device_id)[-1] == ("online", "offline", "unreachable")


def test_agent_reporting_but_probe_failing_is_partial(client, admin, checks):
    token = admin.issue_token(
        admin.add_device("DESKTOP", "desktop", lan_ip="192.168.1.20", probe_port=22)
    )
    checks.reachable = False
    for _ in range(3):
        checks.run(advance_s=1)
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))

    desktop = device(client, "DESKTOP")
    assert (desktop["status"], desktop["status_reason"]) == ("partial", "probe_failed")


def test_device_without_probe_target_follows_the_heartbeat(client, admin, checks):
    device_id = admin.add_device("LAPTOP")
    token = admin.issue_token(device_id)
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))

    checks.run()
    laptop = device(client, "LAPTOP")
    assert laptop["status"] == "online"
    assert laptop["network_status"] is None
    assert checks.probed == []

    checks.run(advance_s=120)
    laptop = device(client, "LAPTOP")
    assert (laptop["status"], laptop["status_reason"]) == ("offline", "no_heartbeat")

    # A heartbeat brings it back without waiting for the next tick.
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
    assert device(client, "LAPTOP")["status"] == "online"
    # Compared as a set: the heartbeat is stamped with the real clock, which is
    # behind the clock this test moved forward, so the two do not sort in order.
    assert set(history(client, device_id)) == {
        ("unknown", "online", "all_ok"),
        ("online", "offline", "no_heartbeat"),
        ("offline", "online", "all_ok"),
    }


def test_new_device_with_probe_and_agent_is_unknown_until_its_first_heartbeat(
    client, admin, checks
):
    device_id = admin.add_device("DESKTOP", "desktop", lan_ip="192.168.1.20", probe_port=22)

    # Just registered: the probe answers, the agent has not had time to report.
    checks.run()
    desktop = device(client, "DESKTOP")
    assert (desktop["status"], desktop["status_reason"]) == ("unknown", "no_data")
    assert desktop["network_status"] == "ok"
    assert history(client, device_id) == []

    # Still nothing once a whole agent timeout has passed: the agent is silent.
    store = client.app.state.store
    timeout = client.app.state.settings.agent_timeout_s
    started = store._clock()
    store._clock = lambda: started + timeout
    checks.run()
    desktop = device(client, "DESKTOP")
    assert (desktop["status"], desktop["status_reason"]) == ("partial", "agent_silent")


def test_new_device_whose_agent_reports_in_time_goes_straight_to_online(client, admin, checks):
    device_id = admin.add_device("DESKTOP", "desktop", lan_ip="192.168.1.20", probe_port=22)
    token = admin.issue_token(device_id)
    checks.run()
    client.post(HEARTBEAT_URL, json=heartbeat_body(), headers=bearer(token))
    checks.run()
    assert device(client, "DESKTOP")["status"] == "online"
    assert history(client, device_id) == [("unknown", "online", "all_ok")]


def test_disabled_device_is_not_probed(client, admin, checks):
    admin.add_device("OLD", "desktop", enabled=False, lan_ip="192.168.1.30", probe_port=22)

    checks.run()

    assert checks.probed == []


def test_status_survives_a_restart(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        device_id = Admin(first).add_device("NAS", "nas", lan_ip="192.168.1.40", probe_port=5000)
        runner = Checks(first)
        runner.reachable = False
        runner.run(times=3)
        assert device(first, "NAS")["status"] == "offline"

    with TestClient(create_app(settings)) as second:
        nas = device(second, "NAS")
        with second.app.state.session_factory() as session:
            rows = session.scalars(
                select(StatusHistory).where(StatusHistory.device_id == device_id)
            ).all()

    assert nas["status"] == "offline"
    assert nas["status_since"] is not None
    assert [(r.from_status, r.to_status) for r in rows] == [("unknown", "offline")]


def test_status_history_of_a_missing_device_is_404(client):
    assert client.get("/api/devices/999/status-history").status_code == 404


def test_tcp_probe_tells_an_open_port_from_a_closed_one():
    # Both sockets stay open for the whole test, so no other process can take
    # either port in between. Bound but not listening: the connection is refused.
    with socket.socket() as listener, socket.socket() as not_listening:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        not_listening.bind(("127.0.0.1", 0))
        open_port = listener.getsockname()[1]
        closed_port = not_listening.getsockname()[1]

        assert asyncio.run(tcp_probe("127.0.0.1", open_port, 2)) is True
        assert asyncio.run(tcp_probe("127.0.0.1", closed_port, 2)) is False
