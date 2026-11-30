"""Power actions over SSH: sleep as a tracked task, and the control-channel check.

Most tests replace the SshRunner and the probe, so no process starts and no
connection opens. The last group runs the real SshRunner against a fake `ssh`
executable (a small script) to check what is actually passed to the subprocess.
"""

import asyncio
import functools
import json
import os
import stat
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.power import ACTIONS, SshRunner, SshTarget
from app.core.powerlogic import SshResult
from app.main import create_app
from app.models import AuditLog, Task
from conftest import Admin, make_settings


def run_async(test):
    """The suite has no async plugin: run an async test body on its own loop."""

    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return wrapper


WRITE = {"X-DeviceHub-Request": "1"}
MAC = "AA:BB:CC:DD:EE:FF"
SECRET = "SECRET-FROM-SSH-STDERR 192.168.0.250 /home/kevin/.ssh/id_power"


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
        self.result = SshResult(0, "ok")
        # The device is up until the sleep is sent; then it is offline.
        self.goes_offline = True
        self.release = threading.Event()
        self.release.set()

    async def run(self, target: SshTarget, action: str, timeout: float | None = None):
        self.calls.append((target.user, target.host, action))
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        if action == "sleep" and self.result.ok and self.goes_offline:
            self.network.up = False
        return self.result


@pytest.fixture
def power_client(tmp_path):
    key = tmp_path / "id_power"
    key.write_text("not a real key")
    settings = make_settings(
        tmp_path,
        ssh_key_path=key,
        sleep_timeout_s=30,
        power_probe_interval_s=0.01,
        wol_timeout_s=30,
        wol_probe_interval_s=0.01,
    )
    with TestClient(create_app(settings)) as client:
        network = Network()
        power = client.app.state.power
        power.probe = network.probe
        power.ssh = FakeSsh(network)
        client.app.state.wake.probe = network.probe
        client.app.state.wake.send = lambda mac, broadcast: None
        client.app.state.wake.packet_gap_s = 0
        client.network = network
        client.ssh = power.ssh
        yield client


def _desktop(client, **fields) -> int:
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


def _sleep(client, device_id):
    return client.post(f"/api/devices/{device_id}/sleep", headers=WRITE)


def _check(client, device_id):
    return client.post(f"/api/devices/{device_id}/power/check", headers=WRITE)


def _finished(client, task_id) -> dict:
    for _ in range(300):
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] not in ("pending", "running", "awaiting_confirmation"):
            return task
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} did not finish")


def _audit(client, action):
    with client.app.state.session_factory() as session:
        return session.scalars(select(AuditLog).where(AuditLog.action == action)).all()


# ---------- sleep ----------


def test_sleep_succeeds_once_the_device_goes_offline(power_client):
    device_id = _desktop(power_client)
    response = _sleep(power_client, device_id)
    assert response.status_code == 202
    body = response.json()
    assert (body["action"], body["source"], body["requested_by"]) == (
        "sleep",
        "web",
        "dev@example.com",
    )

    task = _finished(power_client, body["id"])
    assert task["status"] == "succeeded"
    assert task["success_reason"] == "probe_offline"
    assert task["error_code"] is None
    assert power_client.ssh.calls == [("kevin", "192.168.0.123", "sleep")]


def test_sleep_is_written_to_the_audit_trail(power_client):
    device_id = _desktop(power_client)
    task_id = _sleep(power_client, device_id).json()["id"]
    _finished(power_client, task_id)
    (entry,) = _audit(power_client, "sleep_requested")
    assert (entry.actor, entry.subject) == ("dev@example.com", "DESKTOP")
    assert str(task_id) in entry.detail


def test_sleep_sends_nothing_when_the_device_is_already_off(power_client):
    device_id = _desktop(power_client)
    power_client.network.up = False
    task = _finished(power_client, _sleep(power_client, device_id).json()["id"])
    assert task["status"] == "succeeded"
    assert task["success_reason"] == "already_offline"
    assert power_client.ssh.calls == []


def test_a_failed_ssh_run_fails_the_task_without_leaking_its_output(power_client):
    device_id = _desktop(power_client)
    power_client.ssh.result = SshResult(255, "", SECRET)
    started = _sleep(power_client, device_id)
    task = _finished(power_client, started.json()["id"])
    assert (task["status"], task["error_code"]) == ("failed", "ssh_failed")
    # What ssh printed stays in the log: not in the task, not in any answer.
    assert SECRET not in json.dumps(task)
    assert SECRET not in json.dumps(power_client.get("/api/tasks").json())
    # The device did not go to sleep, and nothing waited for it to.
    assert power_client.network.up is True


def test_a_timed_out_ssh_run_is_not_called_a_failure(power_client):
    device_id = _desktop(power_client)
    power_client.ssh.result = SshResult(None, "", "ssh timed out", timed_out=True)
    task = _finished(power_client, _sleep(power_client, device_id).json()["id"])
    assert (task["status"], task["error_code"]) == ("timeout", "ssh_timeout")
    assert "逾時" in task["result_message"]
    assert "失敗" not in task["result_message"]


def test_a_device_that_stays_up_is_reported_as_blocked(tmp_path):
    key = tmp_path / "id_power"
    key.write_text("x")
    settings = make_settings(
        tmp_path, ssh_key_path=key, sleep_timeout_s=0.2, power_probe_interval_s=0.01
    )
    with TestClient(create_app(settings)) as client:
        network = Network()
        client.app.state.power.probe = network.probe
        client.app.state.power.ssh = FakeSsh(network)
        client.app.state.power.ssh.goes_offline = False
        device_id = _desktop(client)
        task = _finished(client, _sleep(client, device_id).json()["id"])
    assert (task["status"], task["error_code"]) == ("failed", "blocked_by_app")


def test_one_missed_probe_does_not_count_as_offline(power_client):
    device_id = _desktop(power_client)
    power_client.ssh.goes_offline = False
    # online (before sending), then: one miss, back, miss, miss -> offline.
    power_client.network.script = [True, False, True, False, False]
    task = _finished(power_client, _sleep(power_client, device_id).json()["id"])
    assert task["status"] == "succeeded"
    assert power_client.network.probes == 5


def test_a_second_request_gets_the_running_task(power_client):
    device_id = _desktop(power_client)
    power_client.ssh.release.clear()
    first = _sleep(power_client, device_id)
    second = _sleep(power_client, device_id)
    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert len(power_client.ssh.calls) == 1
    power_client.ssh.release.set()
    _finished(power_client, first.json()["id"])
    assert len(_audit(power_client, "sleep_requested")) == 1


# ---------- one remote task per device ----------


def test_a_sleep_is_refused_while_a_wake_runs(power_client):
    device_id = _desktop(power_client)
    power_client.network.up = False  # the wake has to wait for it to come up
    wake = power_client.post(f"/api/devices/{device_id}/wake", headers=WRITE)
    assert wake.status_code == 202
    refused = _sleep(power_client, device_id)
    assert refused.status_code == 409
    assert "喚醒" in refused.json()["detail"]
    assert power_client.ssh.calls == []
    power_client.network.up = True
    _finished(power_client, wake.json()["id"])


def test_a_wake_is_refused_while_a_sleep_runs(power_client):
    device_id = _desktop(power_client)
    power_client.ssh.release.clear()
    sleeping = _sleep(power_client, device_id)
    refused = power_client.post(f"/api/devices/{device_id}/wake", headers=WRITE)
    assert refused.status_code == 409
    assert "睡眠" in refused.json()["detail"]
    power_client.ssh.release.set()
    _finished(power_client, sleeping.json()["id"])
    # Once it is over the device can be woken again.
    assert power_client.post(f"/api/devices/{device_id}/wake", headers=WRITE).status_code == 202


def test_another_device_is_not_held_up(power_client):
    first = _desktop(power_client)
    other = Admin(power_client).add_device(
        "SECOND",
        "desktop",
        network_location="home",
        lan_ip="192.168.0.107",
        probe_port=22,
        power_control="ssh",
        ssh_user="kevin",
    )
    power_client.ssh.release.clear()
    assert _sleep(power_client, first).status_code == 202
    assert _sleep(power_client, other).status_code == 202
    power_client.ssh.release.set()


# ---------- what is refused ----------


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"power_control": "none"}, "沒有設定 SSH 電源控制通道"),
        ({"ssh_user": None}, "SSH 使用者"),
        ({"ssh_user": "-oProxyCommand=x"}, "SSH 使用者"),
        ({"probe_port": None}, "沒有探測埠"),
        ({"enabled": False}, "沒有納入監控"),
        ({"is_server": True, "power_control": "ssh"}, "DeviceHub 伺服器本身"),
    ],
)
def test_sleep_is_refused_when_the_device_is_not_set_up_for_it(power_client, fields, reason):
    device_id = _desktop(power_client, **fields)
    response = _sleep(power_client, device_id)
    assert response.status_code == 409
    assert reason in response.json()["detail"]
    assert power_client.ssh.calls == []
    assert power_client.get("/api/tasks").json()["tasks"] == []


def test_sleep_is_refused_without_a_key_on_the_server(tmp_path):
    settings = make_settings(tmp_path)  # no ssh_key_path
    with TestClient(create_app(settings)) as client:
        device_id = _desktop(client)
        response = _sleep(client, device_id)
        detail = client.get(f"/api/devices/{device_id}").json()
    assert response.status_code == 409
    assert "DEVICEHUB_SSH_KEY_PATH" in response.json()["detail"]
    assert "DEVICEHUB_SSH_KEY_PATH" in detail["sleep_problem"]


def test_a_key_path_that_is_not_a_file_counts_as_no_key(tmp_path):
    settings = make_settings(tmp_path, ssh_key_path=tmp_path / "missing")
    with TestClient(create_app(settings)) as client:
        device_id = _desktop(client)
        assert _sleep(client, device_id).status_code == 409


def test_unknown_device_is_404(power_client):
    assert _sleep(power_client, 999).status_code == 404
    assert _check(power_client, 999).status_code == 404


def test_the_detail_says_whether_sleep_is_possible(power_client):
    ready = _desktop(power_client)
    detail = power_client.get(f"/api/devices/{ready}").json()
    assert (detail["sleep_problem"], detail["power_problem"]) == (None, None)
    no_probe = Admin(power_client).add_device(
        "NOPROBE",
        "desktop",
        network_location="home",
        lan_ip="192.168.0.9",
        power_control="ssh",
        ssh_user="kevin",
    )
    detail = power_client.get(f"/api/devices/{no_probe}").json()
    # A check needs no probe port; only a sleep does (it has to see the device go).
    assert detail["power_problem"] is None
    assert "探測埠" in detail["sleep_problem"]


# ---------- control-channel check ----------


def test_the_check_reports_a_working_channel(power_client):
    device_id = _desktop(power_client)
    response = _check(power_client, device_id)
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert power_client.ssh.calls == [("kevin", "192.168.0.123", "ping")]
    (entry,) = _audit(power_client, "power_check")
    assert (entry.actor, entry.subject, entry.detail) == ("dev@example.com", "DESKTOP", "正常")


def test_the_check_notices_an_answer_that_is_not_powerctls(power_client):
    # ssh worked, but something else answered `ping`: the key is not bound to the
    # forced command, which is exactly what the check is for.
    device_id = _desktop(power_client)
    power_client.ssh.result = SshResult(0, "PING 192.168.0.1: 56 data bytes")
    body = _check(power_client, device_id).json()
    assert body["ok"] is False
    assert "authorized_keys" in body["message"]


def test_a_failed_check_says_so_without_ssh_output(power_client):
    device_id = _desktop(power_client)
    power_client.ssh.result = SshResult(255, "", SECRET)
    response = _check(power_client, device_id)
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert SECRET not in response.text
    (entry,) = _audit(power_client, "power_check")
    assert entry.detail == "失敗"
    assert SECRET not in (entry.detail or "")


def test_a_timed_out_check_says_it_is_not_known(power_client):
    device_id = _desktop(power_client)
    power_client.ssh.result = SshResult(None, "", "ssh timed out", timed_out=True)
    body = _check(power_client, device_id).json()
    assert body["ok"] is False
    assert "逾時" in body["message"]


def test_the_check_is_refused_for_a_device_without_ssh_control(power_client):
    device_id = _desktop(power_client, power_control="none")
    assert _check(power_client, device_id).status_code == 409
    assert power_client.ssh.calls == []


def test_the_check_needs_the_csrf_header(power_client):
    device_id = _desktop(power_client)
    assert power_client.post(f"/api/devices/{device_id}/power/check").status_code == 403
    assert power_client.post(f"/api/devices/{device_id}/sleep").status_code == 403
    assert power_client.ssh.calls == []


# ---------- the settings that make it possible ----------


def test_the_settings_form_saves_power_control(power_client):
    body = {
        "name": "BOX",
        "device_type": "desktop",
        "network_location": "home",
        "lan_ip": "192.168.0.50",
        "power_control": "ssh",
        "ssh_user": "  kevin  ",
    }
    created = power_client.post("/api/settings/devices", json=body, headers=WRITE)
    assert created.status_code == 201
    assert (created.json()["power_control"], created.json()["ssh_user"]) == ("ssh", "kevin")


@pytest.mark.parametrize(
    "fields",
    [
        {"power_control": "ssh"},  # no user
        {"power_control": "ssh", "ssh_user": "-oProxyCommand=evil"},
        {"power_control": "ssh", "ssh_user": "a b"},
        {"power_control": "ssh", "ssh_user": "a@b"},
        {"power_control": "ssh", "ssh_user": "x" * 65},
        {"power_control": "telnet", "ssh_user": "kevin"},
        {"power_control": "ssh", "ssh_user": "kevin", "is_server": True},
    ],
)
def test_the_settings_refuse_bad_power_settings(power_client, fields):
    body = {
        "name": "BOX",
        "device_type": "desktop",
        "network_location": "home",
        "lan_ip": "192.168.0.50",
        **fields,
    }
    response = power_client.post("/api/settings/devices", json=body, headers=WRITE)
    assert response.status_code == 422


def test_a_put_must_carry_the_power_fields(power_client):
    device_id = _desktop(power_client)
    full = power_client.get("/api/settings/devices").json()["devices"][0]
    body = {
        k: full[k]
        for k in full
        if k not in ("id", "takes_agent_token", "probe_target", "created_at", "updated_at")
    }
    del body["ssh_user"]
    response = power_client.put(f"/api/settings/devices/{device_id}", json=body, headers=WRITE)
    assert response.status_code == 422


def test_changing_power_control_is_audited_without_values(power_client):
    device_id = _desktop(power_client)
    full = power_client.get("/api/settings/devices").json()["devices"][0]
    body = {
        k: full[k]
        for k in full
        if k not in ("id", "takes_agent_token", "probe_target", "created_at", "updated_at")
    }
    body["ssh_user"] = "someone_else"
    response = power_client.put(f"/api/settings/devices/{device_id}", json=body, headers=WRITE)
    assert response.status_code == 200
    detail = _audit(power_client, "device_updated")[-1].detail
    assert "SSH 使用者" in detail
    assert "someone_else" not in detail


# ---------- the real runner, against a fake ssh executable ----------

FAKE_SSH = r"""
import json, os, sys, time
with open(os.environ["FAKE_SSH_LOG"], "w") as log:
    json.dump(sys.argv[1:], log)
mode = os.environ.get("FAKE_SSH_MODE", "ok")
if mode == "ok":
    print("ok")
elif mode == "fail":
    sys.stderr.write("Permission denied (publickey).\n")
    sys.exit(255)
elif mode == "hang":
    time.sleep(8)
"""


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch):
    """Path of an executable that records its arguments instead of connecting."""
    script = tmp_path / "fake_ssh.py"
    script.write_text(FAKE_SSH)
    if os.name == "nt":
        launcher = tmp_path / "fake_ssh.cmd"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n')
    else:
        launcher = tmp_path / "fake_ssh.sh"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "argv.json"
    monkeypatch.setenv("FAKE_SSH_LOG", str(log))
    return launcher, log


def _runner(tmp_path, launcher, **overrides) -> SshRunner:
    key = tmp_path / "my keys" / "id power"  # a space: must stay one argument
    key.parent.mkdir(exist_ok=True)
    key.write_text("x")
    return SshRunner(make_settings(tmp_path, ssh_path=str(launcher), ssh_key_path=key, **overrides))


@run_async
async def test_the_runner_passes_a_fixed_argument_list(tmp_path, fake_ssh):
    launcher, log = fake_ssh
    runner = _runner(tmp_path, launcher)
    result = await runner.run(SshTarget("kevin", "192.168.0.123"), "sleep")
    assert (result.ok, result.out) == (True, "ok")
    argv = json.loads(log.read_text())
    key = str(tmp_path / "my keys" / "id power")
    assert argv == [
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "ConnectTimeout=10",
        "-o", "IdentitiesOnly=yes",
        "-i", key,
        "kevin@192.168.0.123",
        "sleep",
    ]  # fmt: skip


@run_async
async def test_the_runner_names_the_known_hosts_file_when_one_is_set(tmp_path, fake_ssh):
    launcher, log = fake_ssh
    known = tmp_path / "known_hosts"
    runner = _runner(tmp_path, launcher, ssh_known_hosts_path=known)
    await runner.run(SshTarget("kevin", "192.168.0.123"), "ping")
    assert f"UserKnownHostsFile={known}" in json.loads(log.read_text())


@run_async
async def test_the_runner_reports_a_failed_run(tmp_path, fake_ssh, monkeypatch):
    launcher, _ = fake_ssh
    monkeypatch.setenv("FAKE_SSH_MODE", "fail")
    result = await _runner(tmp_path, launcher).run(SshTarget("kevin", "192.168.0.123"), "sleep")
    assert (result.ok, result.returncode, result.timed_out) == (False, 255, False)
    assert "Permission denied" in result.err  # kept for the log, not for answers


@run_async
async def test_the_runner_gives_up_on_a_hanging_ssh(tmp_path, fake_ssh, monkeypatch):
    launcher, _ = fake_ssh
    monkeypatch.setenv("FAKE_SSH_MODE", "hang")
    started = time.monotonic()
    result = await _runner(tmp_path, launcher).run(
        SshTarget("kevin", "192.168.0.123"), "sleep", timeout=0.5
    )
    assert result.timed_out is True
    assert result.ok is False
    assert time.monotonic() - started < 6


@run_async
async def test_a_missing_ssh_program_is_a_failed_run_not_an_exception(tmp_path):
    key = tmp_path / "k"
    key.write_text("x")
    runner = SshRunner(
        make_settings(tmp_path, ssh_path=str(tmp_path / "no-such-ssh"), ssh_key_path=key)
    )
    result = await runner.run(SshTarget("kevin", "192.168.0.123"), "ping")
    assert result.ok is False
    assert result.returncode is None


@pytest.mark.parametrize(
    ("user", "host", "action"),
    [
        ("kevin", "192.168.0.123", "rm -rf /"),  # not a whitelisted action
        ("kevin", "192.168.0.123", "sleep; reboot"),
        ("kevin", "192.168.0.123", "SLEEP"),
        ("-oProxyCommand=x", "192.168.0.123", "sleep"),
        ("kevin", "-oProxyCommand=x", "sleep"),
        ("kev in", "192.168.0.123", "sleep"),
        ("kevin", "", "sleep"),
    ],
)
@run_async
async def test_the_runner_refuses_anything_outside_the_whitelist(
    tmp_path, fake_ssh, user, host, action
):
    launcher, log = fake_ssh
    result = await _runner(tmp_path, launcher).run(SshTarget(user, host), action)
    assert result.ok is False
    # ssh was never started.
    assert not log.exists()


def test_the_whitelist_is_exactly_what_powerctl_knows():
    assert ACTIONS == {"ping", "sleep", "shutdown", "shutdown-force", "abort"}


@run_async
async def test_a_whole_sleep_through_the_real_runner(tmp_path, fake_ssh):
    launcher, log = fake_ssh
    key = tmp_path / "id_power"
    key.write_text("x")
    settings = make_settings(
        tmp_path,
        ssh_path=str(launcher),
        ssh_key_path=key,
        power_probe_interval_s=0.01,
        sleep_timeout_s=30,
    )
    with TestClient(create_app(settings)) as client:
        network = Network()
        power = client.app.state.power
        power.probe = network.probe
        device_id = _desktop(client)

        # The fake ssh does not really sleep anything: the "device" goes offline
        # once ssh has run, as the probe sees it.
        original = power.ssh.run

        async def run_then_go_offline(target, action, timeout=None):
            result = await original(target, action, timeout)
            network.up = False
            return result

        power.ssh.run = run_then_go_offline
        task = _finished(client, _sleep(client, device_id).json()["id"])
    assert task["status"] == "succeeded"
    assert json.loads(log.read_text())[-2:] == ["kevin@192.168.0.123", "sleep"]


def test_tasks_of_both_kinds_are_listed(power_client):
    device_id = _desktop(power_client)
    _finished(power_client, _sleep(power_client, device_id).json()["id"])
    power_client.network.up = False
    wake = power_client.post(f"/api/devices/{device_id}/wake", headers=WRITE)
    power_client.network.up = True
    _finished(power_client, wake.json()["id"])
    actions = [t["action"] for t in power_client.get("/api/tasks").json()["tasks"]]
    assert actions == ["wol", "sleep"]
    with power_client.app.state.session_factory() as session:
        assert session.scalar(select(Task).where(Task.action == "sleep")) is not None
