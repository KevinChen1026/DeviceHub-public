"""Deleting a device and creating a task for it at the same moment (review
2026-12: P3-5). Both take TaskGuard.lock, so one finishes before the other
starts looking: either the task exists when the delete checks (409), or the
device is gone when the task is created (404)."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.timeutil import utcnow
from app.main import create_app
from app.models import ACTION_WOL, SOURCE_WEB, TASK_RUNNING, Device, Task
from conftest import Admin, make_settings

WRITE = {"X-DeviceHub-Request": "1"}
MAC = "AA:BB:CC:DD:EE:FF"


@pytest.fixture
def wake_client(tmp_path):
    settings = make_settings(tmp_path, wol_timeout_s=30, wol_probe_interval_s=0.01)
    with TestClient(create_app(settings)) as test_client:
        sent: list[tuple[str, str]] = []

        async def probe(host, port, timeout):
            return False

        service = test_client.app.state.wake
        service.probe = probe
        service.send = lambda mac, broadcast: sent.append((mac, broadcast))
        service.packet_gap_s = 0
        test_client.sent = sent
        yield test_client


def _add_wakeable(client, name="PC") -> int:
    return Admin(client).add_device(
        name,
        device_type="desktop",
        lan_ip="192.168.0.50",
        mac_address=MAC,
        wol_enabled=True,
        probe_port=22,
    )


def _delete(client, device_id, name="PC"):
    return client.delete(
        f"/api/settings/devices/{device_id}", params={"confirm_name": name}, headers=WRITE
    )


def _insert_running_wake(client, device_id) -> int:
    now = utcnow()
    with client.app.state.session_factory.begin() as session:
        task = Task(
            device_id=device_id,
            action=ACTION_WOL,
            params={},
            source=SOURCE_WEB,
            requested_by="dev@example.com",
            status=TASK_RUNNING,
            requested_at=now,
            started_at=now,
            deadline_at=now.replace(year=now.year + 1),
        )
        session.add(task)
        session.flush()
        return task.id


def _device_exists(client, device_id) -> bool:
    with client.app.state.session_factory() as session:
        return session.get(Device, device_id) is not None


def _wait_until_blocked(thread_started: threading.Event) -> None:
    thread_started.wait(5)
    time.sleep(0.3)


def test_delete_waits_for_a_task_being_created_and_then_refuses(wake_client):
    client = wake_client
    device_id = _add_wakeable(client)
    guard = client.app.state.taskguard

    # A task creator is in the middle of its critical section.
    guard.lock.acquire()
    try:
        with ThreadPoolExecutor(1) as pool:
            started = threading.Event()

            def delete():
                started.set()
                return _delete(client, device_id)

            future = pool.submit(delete)
            _wait_until_blocked(started)
            assert not future.done(), "delete went ahead without taking the lock"
            # The creator commits its task, then lets go.
            _insert_running_wake(client, device_id)
            guard.lock.release()
            response = future.result(timeout=10)
    except BaseException:
        if guard.lock.locked():
            guard.lock.release()
        raise
    assert response.status_code == 409
    assert _device_exists(client, device_id)


def test_a_task_waits_for_a_delete_in_progress_and_finds_no_device(wake_client):
    client = wake_client
    device_id = _add_wakeable(client)
    guard = client.app.state.taskguard

    guard.lock.acquire()
    try:
        with ThreadPoolExecutor(1) as pool:
            started = threading.Event()

            def wake():
                started.set()
                return client.post(f"/api/devices/{device_id}/wake", headers=WRITE)

            future = pool.submit(wake)
            _wait_until_blocked(started)
            assert not future.done()
            # The delete runs to the end while the wake waits for the lock.
            with client.app.state.session_factory.begin() as session:
                session.delete(session.get(Device, device_id))
            guard.lock.release()
            response = future.result(timeout=10)
    except BaseException:
        if guard.lock.locked():
            guard.lock.release()
        raise
    assert response.status_code == 404
    assert client.sent == []


def test_delete_releases_the_lock_when_it_refuses(wake_client):
    client = wake_client
    device_id = _add_wakeable(client)
    _insert_running_wake(client, device_id)
    assert _delete(client, device_id).status_code == 409
    assert not client.app.state.taskguard.lock.locked()
    assert _delete(client, device_id, name="wrong").status_code in (400, 409)
    assert not client.app.state.taskguard.lock.locked()


def test_delete_releases_the_lock_for_an_unknown_device(wake_client):
    assert _delete(wake_client, 4242).status_code == 404
    assert not wake_client.app.state.taskguard.lock.locked()


def test_delete_still_works_without_a_running_task(wake_client):
    client = wake_client
    device_id = _add_wakeable(client)
    assert _delete(client, device_id).status_code == 204
    assert not _device_exists(client, device_id)
    assert not client.app.state.taskguard.lock.locked()


def test_delete_still_closes_an_abandoned_task_first(wake_client):
    client = wake_client
    device_id = _add_wakeable(client)
    task_id = _insert_running_wake(client, device_id)
    with client.app.state.session_factory.begin() as session:
        task = session.get(Task, task_id)
        task.deadline_at = utcnow().replace(year=2000)
    assert _delete(client, device_id).status_code == 204


def test_racing_wake_and_delete_never_end_in_a_500_or_a_packet_for_a_deleted_device(wake_client):
    client = wake_client
    for round_number in range(8):
        name = f"PC{round_number}"
        device_id = _add_wakeable(client, name)
        barrier = threading.Barrier(2)

        def wake(device_id=device_id, barrier=barrier):
            barrier.wait(5)
            return client.post(f"/api/devices/{device_id}/wake", headers=WRITE)

        def delete(device_id=device_id, name=name, barrier=barrier):
            barrier.wait(5)
            return _delete(client, device_id, name)

        before = len(client.sent)
        with ThreadPoolExecutor(2) as pool:
            woke, deleted = pool.submit(wake), pool.submit(delete)
            woke, deleted = woke.result(15), deleted.result(15)

        assert woke.status_code in (200, 202, 404), (round_number, woke.status_code)
        assert deleted.status_code in (204, 409), (round_number, deleted.status_code)
        if deleted.status_code == 204:
            # Deleted: no task row is left, and it is a 404 if the wake came later.
            with client.app.state.session_factory() as session:
                left = session.scalar(
                    select(func.count()).select_from(Task).where(Task.device_id == device_id)
                )
            assert left == 0
            # A wake that won the race may already have been running; it is
            # refused the delete, so a 204 here means the wake never started.
            assert woke.status_code == 404, (round_number, woke.status_code)
            assert len(client.sent) == before
        else:
            assert woke.status_code in (200, 202)
            assert _device_exists(client, device_id)
            # Let the wake finish its packets before the next round.
            deadline = time.monotonic() + 5
            while len(client.sent) == before and time.monotonic() < deadline:
                time.sleep(0.02)
