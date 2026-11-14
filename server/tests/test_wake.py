import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.timeutil import utcnow
from app.core.wake import send_magic_packet
from app.main import create_app
from app.models import ACTION_WOL, SOURCE_WEB, TASK_RUNNING, Task
from conftest import DEV_USER, Admin, bearer, heartbeat_body, make_settings

WRITE = {"X-DeviceHub-Request": "1"}
MAC = "AA:BB:CC:DD:EE:FF"


class Network:
    """Stands in for the LAN: records magic packets, answers probes as scripted."""

    def __init__(self) -> None:
        self.packets: list[tuple[str, str]] = []
        self.probes: list[tuple[str, int]] = []
        self.up = False
        # The device comes up once this many probes have been made after the packets.
        self.boots_after: int | None = None
        self.send_error: Exception | None = None

    def send(self, mac: str, broadcast: str) -> None:
        if self.send_error:
            raise self.send_error
        self.packets.append((mac, broadcast))

    async def probe(self, host: str, port: int, timeout: float) -> bool:
        self.probes.append((host, port))
        if self.packets and self.boots_after is not None:
            self.boots_after -= 1
            if self.boots_after <= 0:
                self.up = True
        return self.up


@pytest.fixture
def wake_client(tmp_path):
    settings = make_settings(tmp_path, wol_timeout_s=0.3, wol_probe_interval_s=0.01)
    with TestClient(create_app(settings)) as test_client:
        network = Network()
        service = test_client.app.state.wake
        service.probe = network.probe
        service.send = network.send
        service.packet_gap_s = 0
        test_client.network = network
        yield test_client


def _desktop(client, **fields) -> int:
    values = {
        "network_location": "home",
        "lan_ip": "192.168.0.123",
        "mac_address": MAC,
        "probe_port": 22,
        "wol_enabled": True,
    }
    values.update(fields)
    return Admin(client).add_device("DESKTOP", "desktop", **values)


def _wake(client, device_id):
    return client.post(f"/api/devices/{device_id}/wake", headers=WRITE)


def _finished(client, task_id) -> dict:
    """Poll like the dashboard does until the task is no longer running."""
    for _ in range(300):
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] != TASK_RUNNING:
            return task
        time.sleep(0.01)
    raise AssertionError("task never finished")


def test_wake_succeeds_once_the_probe_port_answers(wake_client):
    device_id = _desktop(wake_client)
    wake_client.network.boots_after = 3

    response = _wake(wake_client, device_id)

    assert response.status_code == 202
    started = response.json()
    assert (started["status"], started["action"], started["source"]) == (
        TASK_RUNNING,
        ACTION_WOL,
        SOURCE_WEB,
    )
    assert (started["requested_by"], started["device_name"]) == (DEV_USER, "DESKTOP")
    assert started["deadline_at"] is not None

    task = _finished(wake_client, started["id"])
    assert (task["status"], task["success_reason"], task["error_code"]) == (
        "succeeded",
        "probe_port",
        None,
    )
    assert task["completed_at"] is not None
    # Three packets, to the default broadcast address, and probes on the LAN IP.
    assert wake_client.network.packets == [(MAC, "255.255.255.255")] * 3
    assert set(wake_client.network.probes) == {("192.168.0.123", 22)}


def test_wake_uses_the_devices_own_broadcast_address(wake_client):
    device_id = _desktop(wake_client, wol_broadcast="192.168.0.255")
    wake_client.network.boots_after = 1

    _finished(wake_client, _wake(wake_client, device_id).json()["id"])

    assert wake_client.network.packets[0] == (MAC, "192.168.0.255")


def test_wake_of_a_device_that_is_already_on_sends_nothing(wake_client):
    device_id = _desktop(wake_client)
    wake_client.network.up = True

    task = _finished(wake_client, _wake(wake_client, device_id).json()["id"])

    assert (task["status"], task["success_reason"]) == ("succeeded", "already_online")
    assert wake_client.network.packets == []


def test_wake_times_out_when_the_device_never_answers(wake_client):
    device_id = _desktop(wake_client)

    task = _finished(wake_client, _wake(wake_client, device_id).json()["id"])

    assert (task["status"], task["error_code"], task["success_reason"]) == (
        "timeout",
        "timeout",
        None,
    )
    # The packets did go out: that alone is not success.
    assert len(wake_client.network.packets) == 3


def test_agent_heartbeat_counts_as_awake(wake_client):
    # No probe port: only the agent can show that the device came up.
    device_id = _desktop(wake_client, probe_port=None)
    token = Admin(wake_client).issue_token(device_id)
    started = _wake(wake_client, device_id).json()

    response = wake_client.post(
        "/api/agent/heartbeat", json=heartbeat_body(), headers=bearer(token)
    )
    assert response.status_code == 200

    task = _finished(wake_client, started["id"])
    assert (task["status"], task["success_reason"]) == ("succeeded", "agent_heartbeat")
    assert wake_client.network.probes == []


def test_second_wake_while_one_is_running_returns_the_same_task(tmp_path):
    settings = make_settings(tmp_path, wol_timeout_s=30, wol_probe_interval_s=0.01)
    with TestClient(create_app(settings)) as client:
        network = Network()
        client.app.state.wake.probe = network.probe
        client.app.state.wake.send = network.send
        client.app.state.wake.packet_gap_s = 0
        device_id = _desktop(client)

        first = _wake(client, device_id)
        second = _wake(client, device_id)

        assert (first.status_code, second.status_code) == (202, 200)
        assert second.json()["id"] == first.json()["id"]
        listed = client.get("/api/tasks", params={"device_id": device_id}).json()["tasks"]
        assert len(listed) == 1

        # Once it has finished, a new request starts a new task.
        network.up = True
        _finished(client, first.json()["id"])
        third = _wake(client, device_id)
        assert third.status_code == 202
        assert third.json()["id"] != first.json()["id"]


def test_send_failure_fails_the_task(wake_client):
    device_id = _desktop(wake_client)
    wake_client.network.send_error = OSError("Network is unreachable")

    task = _finished(wake_client, _wake(wake_client, device_id).json()["id"])

    assert (task["status"], task["error_code"]) == ("failed", "send_failed")
    assert "Network is unreachable" in task["result_message"]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"wol_enabled": False}, "沒有啟用 Wake-on-LAN"),
        ({"mac_address": None}, "沒有設定 MAC 位址"),
        (
            {"network_location": "remote", "tailscale_address": "100.64.0.1"},
            "外地設備無法用 Wake-on-LAN 喚醒",
        ),
        ({"enabled": False}, "沒有納入監控"),
    ],
)
def test_wake_is_refused_for_devices_not_set_up_for_it(wake_client, fields, message):
    device_id = _desktop(wake_client, **fields)

    response = _wake(wake_client, device_id)

    assert response.status_code == 409
    assert message in response.json()["detail"]
    assert wake_client.get("/api/tasks").json()["tasks"] == []
    assert wake_client.network.packets == []


def test_wake_of_an_unknown_device_is_404(wake_client):
    assert _wake(wake_client, 999).status_code == 404


def test_wake_needs_the_dashboard_header(wake_client):
    device_id = _desktop(wake_client)

    response = wake_client.post(f"/api/devices/{device_id}/wake")

    assert response.status_code == 403
    assert wake_client.network.packets == []


def test_wake_and_tasks_need_an_allowed_user(tmp_path):
    settings = make_settings(tmp_path, dev_user="", allowed_users="owner@example.com")
    with TestClient(create_app(settings)) as client:
        device_id = _desktop(client)
        stranger = {"Tailscale-User-Login": "stranger@example.com", **WRITE}

        assert client.post(f"/api/devices/{device_id}/wake", headers=WRITE).status_code == 401
        assert client.post(f"/api/devices/{device_id}/wake", headers=stranger).status_code == 403
        assert client.get("/api/tasks").status_code == 401
        assert client.get("/api/tasks/1").status_code == 401


def test_tasks_are_listed_newest_first_and_filtered_by_device(wake_client):
    wake_client.network.up = True
    first = _desktop(wake_client)
    second = Admin(wake_client).add_device(
        "OTHER",
        "desktop",
        network_location="home",
        lan_ip="192.168.0.107",
        mac_address="11:22:33:44:55:66",
        probe_port=22,
        wol_enabled=True,
    )
    ids = [_wake(wake_client, device).json()["id"] for device in (first, second, first)]
    for task_id in ids:
        _finished(wake_client, task_id)

    everything = wake_client.get("/api/tasks").json()["tasks"]
    assert [task["id"] for task in everything] == ids[::-1]
    assert [task["device_name"] for task in everything] == ["DESKTOP", "OTHER", "DESKTOP"]

    only_first = wake_client.get("/api/tasks", params={"device_id": first}).json()["tasks"]
    assert [task["id"] for task in only_first] == [ids[2], ids[0]]
    assert wake_client.get("/api/tasks/999").status_code == 404


def test_tasks_left_running_by_a_previous_run_are_closed_on_startup(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        device_id = _desktop(client)
        now = utcnow()
        with client.app.state.session_factory.begin() as session:
            session.add(
                Task(
                    device_id=device_id,
                    action=ACTION_WOL,
                    source=SOURCE_WEB,
                    requested_by=DEV_USER,
                    status=TASK_RUNNING,
                    requested_at=now,
                    started_at=now,
                )
            )

    with TestClient(create_app(settings)) as client:
        with client.app.state.session_factory() as session:
            task = session.scalars(select(Task)).one()
        assert (task.status, task.error_code) == ("failed", "interrupted")
        assert task.completed_at is not None


def test_magic_packet_is_six_ff_then_the_mac_sixteen_times(monkeypatch):
    sent = []

    class FakeSocket:
        def __init__(self, *args) -> None:
            self.options = []

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            pass

        def setsockopt(self, *args) -> None:
            self.options.append(args)

        def sendto(self, data, address) -> None:
            sent.append((data, address))

    monkeypatch.setattr("app.core.wake.socket.socket", FakeSocket)

    send_magic_packet("aa-bb-cc-dd-ee-ff", "192.168.0.255")

    mac = bytes.fromhex("aabbccddeeff")
    assert sent == [(b"\xff" * 6 + mac * 16, ("192.168.0.255", 9))]
    with pytest.raises(ValueError, match="not a MAC address"):
        send_magic_packet("aa:bb", "192.168.0.255")
