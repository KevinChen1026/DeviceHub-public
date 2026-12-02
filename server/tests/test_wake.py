import asyncio
import contextlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.timeutil import utcnow
from app.core.wake import PACKET_GAP_S, WakeService, send_magic_packet
from app.main import create_app
from app.models import ACTION_WOL, SOURCE_WEB, TASK_RUNNING, AuditLog, Task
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
    # A long timeout: a wake that is meant to succeed must not lose a race against
    # the clock on a slow machine. The one test that wants the timeout to run out
    # shortens it itself (see test_wake_times_out_when_the_device_never_answers).
    settings = make_settings(tmp_path, wol_timeout_s=30, wol_probe_interval_s=0.01)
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
    # _wake measures the timeout with the event loop's own clock (no injection
    # point), so this waits in real time. Only the lower bound matters here: a
    # slow machine makes the test slower, never wrong.
    wake_client.app.state.settings.wol_timeout_s = 0.2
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


def test_simultaneous_wakes_create_exactly_one_task(wake_client):
    """Several requests in flight at once, from separate threads released together.

    (The test above sends them one after the other and so cannot tell a lock from
    no lock.)
    """
    device_id = _desktop(wake_client)
    count = 8
    barrier = threading.Barrier(count)

    def request(_):
        barrier.wait(timeout=10)
        return _wake(wake_client, device_id)

    with ThreadPoolExecutor(max_workers=count) as pool:
        responses = list(pool.map(request, range(count)))

    assert sorted(r.status_code for r in responses) == [200] * (count - 1) + [202]
    assert len({r.json()["id"] for r in responses}) == 1
    listed = wake_client.get("/api/tasks", params={"device_id": device_id}).json()["tasks"]
    assert len(listed) == 1
    with wake_client.app.state.session_factory() as session:
        assert len(session.scalars(select(Task)).all()) == 1
        audited = [e for e in session.scalars(select(AuditLog)) if e.action == "wake_requested"]
    assert len(audited) == 1
    # One runner, so one set of packets.
    deadline = time.monotonic() + 10
    while len(wake_client.network.packets) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(wake_client.network.packets) == 3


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
    ids = []
    for device in (first, second, first):
        # Each finished before the next, or the third would join the first.
        ids.append(_finished(wake_client, _wake(wake_client, device).json()["id"])["id"])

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


# ---------- results that cannot be recorded (P2-1) ----------


def _flaky_writes(service, failures: int | None):
    """Make recording a result fail `failures` times (None: always)."""
    from sqlalchemy.exc import OperationalError

    real = service._write_outcome
    calls = []

    def write(task_id, outcome):
        calls.append(task_id)
        if failures is None or len(calls) <= failures:
            raise OperationalError("UPDATE tasks", {}, Exception("database is locked"))
        real(task_id, outcome)

    service._write_outcome = write
    service.finish_retry_delays = (0, 0, 0)
    return calls


def _runners_done(service) -> None:
    for _ in range(300):
        if not service._running_ids:
            return
        time.sleep(0.01)
    raise AssertionError("runner never finished")


def _add_task(client, device_id, deadline_in_s: float) -> int:
    now = utcnow()
    with client.app.state.session_factory.begin() as session:
        task = Task(
            device_id=device_id,
            action=ACTION_WOL,
            source=SOURCE_WEB,
            requested_by=DEV_USER,
            status=TASK_RUNNING,
            requested_at=now,
            started_at=now,
            deadline_at=now + timedelta(seconds=deadline_in_s),
        )
        session.add(task)
        session.flush()
        return task.id


def _task_row(client, task_id) -> Task:
    with client.app.state.session_factory() as session:
        return session.get(Task, task_id)


def test_result_is_recorded_once_the_database_answers_again(wake_client):
    device_id = _desktop(wake_client)
    wake_client.network.up = True
    calls = _flaky_writes(wake_client.app.state.wake, failures=2)

    task = _finished(wake_client, _wake(wake_client, device_id).json()["id"])

    assert (task["status"], task["success_reason"]) == ("succeeded", "already_online")
    assert len(calls) == 3


def test_wake_whose_result_was_lost_does_not_block_the_device(wake_client):
    device_id = _desktop(wake_client)
    wake_client.network.up = True
    service = wake_client.app.state.wake
    calls = _flaky_writes(service, failures=None)

    first = _wake(wake_client, device_id).json()["id"]
    _runners_done(service)
    # Bounded: the first attempt and one per retry delay, then it gives up.
    assert len(calls) == 4
    assert _task_row(wake_client, first).status == TASK_RUNNING

    del service._write_outcome  # the database works again
    with wake_client.app.state.session_factory.begin() as session:
        session.get(Task, first).deadline_at = utcnow() - timedelta(seconds=1)
    second = _wake(wake_client, device_id)

    assert second.status_code == 202
    assert second.json()["id"] != first
    closed = _task_row(wake_client, first)
    assert (closed.status, closed.error_code) == ("failed", "interrupted")
    assert closed.completed_at is not None


def test_task_past_its_deadline_is_kept_while_its_runner_works(wake_client):
    device_id = _desktop(wake_client)
    task_id = _add_task(wake_client, device_id, deadline_in_s=-60)
    wake_client.app.state.wake._running_ids.add(task_id)

    response = _wake(wake_client, device_id)

    assert (response.status_code, response.json()["id"]) == (200, task_id)


def test_device_with_an_abandoned_wake_can_be_deleted(wake_client):
    device_id = _desktop(wake_client)
    _add_task(wake_client, device_id, deadline_in_s=-60)

    response = wake_client.delete(
        f"/api/settings/devices/{device_id}", params={"confirm_name": "DESKTOP"}, headers=WRITE
    )

    assert response.status_code == 204


def test_device_with_a_wake_before_its_deadline_cannot_be_deleted(wake_client):
    device_id = _desktop(wake_client)
    _add_task(wake_client, device_id, deadline_in_s=60)

    response = wake_client.delete(
        f"/api/settings/devices/{device_id}", params={"confirm_name": "DESKTOP"}, headers=WRITE
    )

    assert response.status_code == 409


# ---------- devices without a probe port (P2-6) ----------


def test_wake_without_probe_port_sends_packets_although_the_agent_reported_recently(
    wake_client,
):
    # The agent's last heartbeat is seconds old, but the machine may have shut
    # down right after it: only a probe could tell, and there is none.
    wake_client.app.state.settings.wol_timeout_s = 0.2  # ends with a timeout
    device_id = _desktop(wake_client, probe_port=None)
    token = Admin(wake_client).issue_token(device_id)
    wake_client.post("/api/agent/heartbeat", json=heartbeat_body(), headers=bearer(token))

    task = _finished(wake_client, _wake(wake_client, device_id).json()["id"])

    assert len(wake_client.network.packets) == 3
    assert task["success_reason"] != "already_online"


# ---------- the endpoint keeps database work off the event loop ----------


def test_wake_endpoint_reads_the_device_name_off_the_event_loop(wake_client, monkeypatch):
    import asyncio

    import app.api.tasks as tasks_api

    real = tasks_api._device_name
    on_loop = []

    def device_name(request, device_id):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real(request, device_id)

    monkeypatch.setattr(tasks_api, "_device_name", device_name)
    wake_client.network.up = True
    device_id = _desktop(wake_client)

    response = _wake(wake_client, device_id)

    assert response.json()["device_name"] == "DESKTOP"
    assert on_loop == [False]


def test_a_wake_is_in_the_audit_trail_and_stays_after_the_device_is_deleted(tmp_path):
    settings = make_settings(tmp_path, wol_timeout_s=30, wol_probe_interval_s=0.01)
    with TestClient(create_app(settings)) as client:
        network = Network()
        client.app.state.wake.probe = network.probe
        client.app.state.wake.send = network.send
        client.app.state.wake.packet_gap_s = 0
        device_id = _desktop(client)

        first = _wake(client, device_id).json()
        # A second request while it runs starts nothing, so it is not recorded.
        _wake(client, device_id)
        network.up = True
        _finished(client, first["id"])

        deleted = client.delete(
            f"/api/settings/devices/{device_id}", params={"confirm_name": "DESKTOP"}, headers=WRITE
        )
        assert deleted.status_code == 204
        entries = client.get("/api/settings/audit").json()["entries"]

    wakes = [e for e in entries if e["action"] == "wake_requested"]
    assert [(e["actor"], e["subject"]) for e in wakes] == [(DEV_USER, "DESKTOP")]
    assert f"#{first['id']}" in wakes[0]["detail"]
    assert "web" in wakes[0]["detail"]


# ---------- a request cut off half way, and the deadline (G-M2, G-L3) ----------


def test_a_wake_whose_request_is_cancelled_still_runs(wake_client):
    device_id = _desktop(wake_client)
    wake_client.network.boots_after = 2
    service = wake_client.app.state.wake
    gate = threading.Event()
    real = service._create

    def slow_create(*args):
        gate.wait(10)
        return real(*args)

    service._create = slow_create

    async def request_then_cancel():
        request = asyncio.ensure_future(service.request(device_id, DEV_USER, SOURCE_WEB))
        await asyncio.sleep(0.1)  # in the database step by now
        request.cancel()
        gate.set()
        with contextlib.suppress(asyncio.CancelledError):
            await request

    wake_client.portal.call(request_then_cancel)
    deadline = time.monotonic() + 10
    while not wake_client.get("/api/tasks").json()["tasks"] and time.monotonic() < deadline:
        time.sleep(0.01)
    (task,) = wake_client.get("/api/tasks").json()["tasks"]
    # Created means run: not left "running" with no runner to hold the device.
    assert _finished(wake_client, task["id"])["status"] == "succeeded"
    assert len(wake_client.network.packets) == 3


def test_a_new_wake_is_its_runners_before_the_lock_is_let_go(wake_client):
    # Registered under TaskGuard.lock, in the same step that creates it: a
    # close_abandoned() in between must not take it for abandoned.
    device_id = _desktop(wake_client)
    service = wake_client.app.state.wake
    running = _LockWatch(service._create_lock)
    service.guard.running_ids = service._running_ids = running
    wake_client.network.up = True

    _finished(wake_client, _wake(wake_client, device_id).json()["id"])

    assert running.locked_on_add == [True]


class _LockWatch(set):
    """A running-ids set that notes whether the lock was held at each add."""

    def __init__(self, lock) -> None:
        super().__init__()
        self._lock = lock
        self.locked_on_add: list[bool] = []

    def add(self, item) -> None:
        self.locked_on_add.append(self._lock.locked())
        super().add(item)


@pytest.mark.parametrize("interval", [0.5, 10])
def test_a_wake_is_given_time_for_its_last_probe_before_its_deadline(tmp_path, interval):
    settings = make_settings(tmp_path, wol_timeout_s=90, wol_probe_interval_s=interval)
    service = WakeService(SimpleNamespace(settings=settings))
    probe = settings.probe_timeout_s
    # The first probe, the packets, the wait, and one more pause and probe
    # that can start just before the wait ends.
    steps = probe + 2 * PACKET_GAP_S + settings.wol_timeout_s + interval + probe
    assert service._budget_s() > steps
