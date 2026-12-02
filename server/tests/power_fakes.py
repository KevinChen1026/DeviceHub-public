"""Stand-ins and helpers for the power tests (test_power.py, test_shutdown.py):
a fake LAN, a fake ssh, and the small functions that drive the API."""

import asyncio
import functools
import threading
import time

from sqlalchemy import select

from app.core.power import SshTarget
from app.core.powerlogic import SshResult
from app.models import AuditLog
from conftest import Admin

WRITE = {"X-DeviceHub-Request": "1"}
MAC = "AA:BB:CC:DD:EE:FF"
SECRET = "SECRET-FROM-SSH-STDERR 192.168.0.250 /home/kevin/.ssh/id_power"

# What takes a device offline when it is sent and works.
OFFLINE_ACTIONS = frozenset({"sleep", "shutdown", "shutdown-force"})


def run_async(test):
    """The suite has no async plugin: run an async test body on its own loop."""

    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return wrapper


class Network:
    """Stands in for the LAN: answers probes as scripted."""

    def __init__(self) -> None:
        self.probes = 0
        self.up = True
        # When set, answers are taken from here (then `up`), whatever happens.
        self.script: list[bool] = []

    async def probe(self, host: str, port: int, timeout: float) -> bool:
        self.probes += 1
        if self.script:
            return self.script.pop(0)
        return self.up


class FakeSsh:
    """Stands in for SshRunner: records every call, answers as scripted."""

    def __init__(self, network: Network) -> None:
        self.network = network
        self.calls: list[tuple[str, str, str]] = []
        # The answer to any action, unless `results` has one for that action.
        self.result = SshResult(0, "ok")
        self.results: dict[str, SshResult] = {}
        # Actions that do not take the device offline even though they work
        # (the shutdown was cancelled on the device, or is slow). By default
        # every one of OFFLINE_ACTIONS does.
        self.stays_up: set[str] = set()
        self.release = threading.Event()
        self.release.set()

    @property
    def goes_offline(self) -> bool:
        return not self.stays_up

    @goes_offline.setter
    def goes_offline(self, value: bool) -> None:
        self.stays_up = set() if value else set(OFFLINE_ACTIONS)

    @property
    def actions(self) -> list[str]:
        return [action for _user, _host, action in self.calls]

    async def run(self, target: SshTarget, action: str, timeout: float | None = None):
        self.calls.append((target.user, target.host, action))
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        result = self.results.get(action, self.result)
        if action in OFFLINE_ACTIONS and action not in self.stays_up and result.ok:
            self.network.up = False
        return result


def desktop(client, **fields) -> int:
    values = {
        "network_location": "home",
        "lan_ip": "192.168.0.123",
        "mac_address": MAC,
        "probe_port": 22,
        "wol_enabled": True,
        "power_control": "ssh",
        "ssh_user": "kevin",
    }
    values.update(fields)
    return Admin(client).add_device("DESKTOP", "desktop", **values)


def sleep(client, device_id):
    return client.post(f"/api/devices/{device_id}/sleep", headers=WRITE)


def check(client, device_id):
    return client.post(f"/api/devices/{device_id}/power/check", headers=WRITE)


def shutdown(client, device_id):
    return client.post(f"/api/devices/{device_id}/shutdown", headers=WRITE)


def abort(client, device_id):
    return client.post(f"/api/devices/{device_id}/shutdown/abort", headers=WRITE)


def force(client, device_id):
    return client.post(f"/api/devices/{device_id}/shutdown/force", headers=WRITE)


ACTIVE = ("pending", "running", "awaiting_confirmation")


def finished(client, task_id) -> dict:
    """Poll like the dashboard does until the task is no longer unfinished."""
    for _ in range(400):
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] not in ACTIVE:
            return task
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} did not finish")


def reaches(client, task_id, status: str) -> dict:
    """Poll until the task has the given status."""
    task = {}
    for _ in range(400):
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] == status:
            return task
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} is {task.get('status')!r}, not {status!r}")


def audit(client, action):
    with client.app.state.session_factory() as session:
        return session.scalars(select(AuditLog).where(AuditLog.action == action)).all()
