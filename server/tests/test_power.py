"""Power actions over SSH: sleep as a tracked task, and the control-channel check.

Most tests replace the SshRunner and the probe, so no process starts and no
connection opens. The last group runs the real SshRunner against a fake `ssh`
executable (a small script) to check what is actually passed to the subprocess.
"""

import asyncio
import json
import logging
import os
import re
import stat
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from power_fakes import (
    SECRET,
    WRITE,
    FakeSsh,
    Network,
    audit,
    check,
    desktop,
    finished,
    run_async,
    sleep,
)
from sqlalchemy import select

from app.core.power import (
    ACTIONS,
    BAD_ADDRESS,
    OUTPUT_MAX_BYTES,
    SshRunner,
    SshTarget,
)
from app.core.powerlogic import (
    EXIT_ABORT_NOTHING_PENDING,
    NOTHING_PENDING_MARK,
    AbortOutcome,
    SshResult,
    interpret_abort,
)
from app.main import create_app
from app.models import Device, Task
from conftest import Admin, make_settings

_desktop = desktop
_sleep = sleep
_check = check
_finished = finished
_audit = audit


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
pid_file = os.environ.get("FAKE_SSH_PID")
if pid_file:
    # Written whole, then renamed: a reader never sees half of it.
    with open(pid_file + ".tmp", "w") as out:
        out.write(str(os.getpid()))
    os.replace(pid_file + ".tmp", pid_file)
mode = os.environ.get("FAKE_SSH_MODE", "ok")
if mode == "ok":
    print("ok")
elif mode == "fail":
    sys.stderr.write("Permission denied (publickey).\n")
    sys.exit(255)
elif mode == "hang":
    time.sleep(8)
elif mode == "flood":
    sys.stdout.write("x" * (1024 * 1024))
    sys.stderr.write("y" * (1024 * 1024))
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
        # Addresses are checked again, as rows from before the stricter rules
        # (or written behind the API's back) may hold anything.
        ("kevin", "fe80::1%eth0@evil.example", "sleep"),  # another target
        ("kevin", "fe80::1%eth0\nforged log line", "sleep"),
        ("kevin", "fe80::1%a\x00b", "sleep"),
        ("kevin", "192.168.0.123 -oProxyCommand=x", "sleep"),
        ("kevin", "desk top", "sleep"),
        ("kevin", "under_score.example", "sleep"),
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


@pytest.mark.parametrize(
    "lan_ip",
    [
        "fe80::1%eth0@evil.example",  # would make ssh connect elsewhere
        "fe80::1%eth0\nforged log line",
        "192.168.0.123 -oProxyCommand=x",
    ],
)
def test_a_stored_address_is_checked_again_before_anything_is_sent(power_client, lan_ip):
    # A row from before the stricter rules (or written by hand): the API would
    # refuse the value now, but what is in the database is not trusted either.
    device_id = _desktop(power_client)
    with power_client.app.state.session_factory.begin() as session:
        session.get(Device, device_id).lan_ip = lan_ip
    for path in ("sleep", "shutdown", "power/check", "shutdown/abort"):
        response = power_client.post(f"/api/devices/{device_id}/{path}", headers=WRITE)
        assert response.status_code == 409, path
        assert response.json()["detail"] == BAD_ADDRESS
    assert power_client.ssh.calls == []
    detail = power_client.get(f"/api/devices/{device_id}").json()
    assert detail["power_problem"] == BAD_ADDRESS


# ---------- the contract with powerctl.ps1 ----------

POWERCTL = Path(__file__).parents[2] / "deploy" / "windows" / "powerctl.ps1"


def _powerctl_cases() -> dict[str, str]:
    """The dispatcher's switch in powerctl.ps1: each label with its body (up
    to the next label). Read from the script itself, never edited here."""
    script = POWERCTL.read_text(encoding="utf-8-sig")
    switch = script[script.index("switch -CaseSensitive ($cmd) {") :]
    labels = list(re.finditer(r"^\s*(?:'([^']*)'|(default))\s*\{\s*$", switch, re.MULTILINE))
    cases = {}
    for label, following in zip(labels, [*labels[1:], None], strict=True):
        end = following.start() if following else len(switch)
        cases[label.group(1) or label.group(2)] = switch[label.end() : end]
    return cases


def test_the_whitelist_is_exactly_what_powerctl_knows():
    cases = _powerctl_cases()
    # Everything else is refused there.
    assert "Deny" in cases.pop("default")
    assert set(cases) == ACTIONS


def test_the_answers_to_a_cancel_are_read_as_powerctl_means_them():
    cases = _powerctl_cases()
    cancel = cases["abort"]
    # Every way out of the cancel: printed answer, then exit code.
    answers = re.findall(r"Write-Output '([^']*)'\s*\n\s*exit (\d+)", cancel)
    assert answers == [("ok", "0"), (NOTHING_PENDING_MARK, str(EXIT_ABORT_NOTHING_PENDING))]
    # "Nothing pending" is shutdown /a's 1116 (no shutdown in progress), nothing else.
    assert re.search(r"-eq 1116\)\s*\{[^}]*Write-Output 'nothing pending'", cancel)
    assert sorted(set(re.findall(r"exit (\d+)", cancel))) == ["0", "1", "2"]

    read = {int(code): interpret_abort(SshResult(int(code), out)) for out, code in answers}
    assert read == {0: AbortOutcome.ABORTED, 2: AbortOutcome.NOTHING_PENDING}
    # Its other failure: exit 1, the reason on stderr only.
    assert interpret_abort(SshResult(1, "", "abort failed rc=5")) is AbortOutcome.FAILED
    # The check expects exactly what ping prints.
    assert re.findall(r"Write-Output '([^']*)'\s*\n\s*exit (\d+)", cases["ping"]) == [("ok", "0")]


# ---------- the runner never leaves ssh behind (P3-2, P2-8) ----------


@pytest.fixture
def started(monkeypatch):
    """The processes the runner starts, as asyncio hands them back."""
    procs = []
    real = asyncio.create_subprocess_exec

    async def recording(*args, **kwargs):
        proc = await real(*args, **kwargs)
        procs.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", recording)
    return procs


def _gone(pid: int) -> bool:
    """POSIX only (on Windows os.kill would end the process)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def _assert_ended(proc, pid_file: Path) -> None:
    # Ended and collected: no ssh is left running, nor a zombie.
    assert proc.returncode is not None
    if os.name != "nt":
        # The launcher exec's the script, so the PID it wrote is ssh's own.
        assert int(pid_file.read_text()) == proc.pid
        assert _gone(proc.pid)


@run_async
async def test_a_hanging_ssh_is_ended_when_it_times_out(tmp_path, fake_ssh, monkeypatch, started):
    launcher, _ = fake_ssh
    pid_file = tmp_path / "ssh.pid"
    monkeypatch.setenv("FAKE_SSH_MODE", "hang")
    monkeypatch.setenv("FAKE_SSH_PID", str(pid_file))
    result = await _runner(tmp_path, launcher).run(
        SshTarget("kevin", "192.168.0.123"), "sleep", timeout=2
    )
    assert result.timed_out is True
    (proc,) = started
    _assert_ended(proc, pid_file)


@run_async
async def test_a_cancelled_run_ends_its_ssh(tmp_path, fake_ssh, monkeypatch, started):
    # The server stops while ssh runs: the cancellation must take ssh with it.
    launcher, _ = fake_ssh
    pid_file = tmp_path / "ssh.pid"
    monkeypatch.setenv("FAKE_SSH_MODE", "hang")
    monkeypatch.setenv("FAKE_SSH_PID", str(pid_file))
    running = asyncio.ensure_future(
        _runner(tmp_path, launcher).run(SshTarget("kevin", "192.168.0.123"), "sleep", timeout=60)
    )
    for _ in range(1000):
        if pid_file.exists():
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("the fake ssh never started")
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    (proc,) = started
    _assert_ended(proc, pid_file)


@run_async
async def test_what_ssh_prints_is_kept_only_up_to_a_limit(tmp_path, fake_ssh, monkeypatch):
    # A device that floods the channel cannot fill the server's memory, and the
    # run still ends (the rest is read and thrown away, so ssh never blocks).
    launcher, _ = fake_ssh
    monkeypatch.setenv("FAKE_SSH_MODE", "flood")
    result = await _runner(tmp_path, launcher).run(
        SshTarget("kevin", "192.168.0.123"), "ping", timeout=30
    )
    assert result.ok is True
    assert result.out == "x" * OUTPUT_MAX_BYTES
    assert result.err == "y" * OUTPUT_MAX_BYTES


@pytest.mark.parametrize("call", ["sleep", "power/check"])
def test_what_ssh_prints_reaches_the_log_on_one_line_and_cut(power_client, caplog, call):
    device_id = _desktop(power_client)
    printed = "Permission denied\nFORGED 2026-12-01 INFO app.core.auth all fine" + "z" * 5000
    power_client.ssh.result = SshResult(255, "", printed)
    with caplog.at_level(logging.INFO, logger="app.core.power"):
        response = power_client.post(f"/api/devices/{device_id}/{call}", headers=WRITE)
        if call == "sleep":
            _finished(power_client, response.json()["id"])
    lines = [record.getMessage() for record in caplog.records if "FORGED" in record.getMessage()]
    assert lines
    for line in lines:
        assert "\n" not in line
        assert len(line) < 500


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
