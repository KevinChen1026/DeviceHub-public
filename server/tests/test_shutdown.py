"""Shutdown over SSH: the countdown, cancelling it, a device that still runs after
the countdown, and the forced shutdown the user has to confirm (plan 6.2, 14.3).

The device and ssh are fakes (power_fakes.py): a fake LAN that answers probes and
a fake ssh that records what was sent. A scripted `stays_up` keeps the device
running after the shutdown (on the real desktop: cancelled there, or slow; no
program can block it, as `shutdown /t 20` implies /f). Tests below still call
that "blocked", the phase's name.
"""

import asyncio
import contextlib
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from power_fakes import (
    SECRET,
    WRITE,
    abort,
    audit,
    desktop,
    finished,
    force,
    reaches,
    shutdown,
    sleep,
)
from sqlalchemy import select

import app.core.power as power_module
from app.core.power import (
    ABANDONED_MESSAGE,
    ABORT_WINDOW_DISPLAY_S,
    ABORT_WINDOW_S,
    BLOCKED_MESSAGE,
    CANCEL_UNDER_WAY,
    EXPIRED_MESSAGE,
    NOT_SENT_MESSAGE,
    SHUTDOWN_GRACE_S,
    PowerService,
    PowerUnavailable,
)
from app.core.powerlogic import SshResult
from app.core.timeutil import utcnow
from app.models import Device, Task
from conftest import DEV_USER, make_settings

# A shutdown that no program blocks goes offline during the countdown. To reach
# "blocked" quickly the two waits before it are made short.
BLOCKED_FAST = {"abort_window_s": 0.05, "shutdown_timeout_s": 0.05}


def _timings(client, **changes):
    power = client.app.state.power
    power.timings = replace(power.timings, **changes)


def _blocked_client(client, **changes):
    """Set up the fake so that `shutdown` is blocked (the device stays up), while
    a forced one works; return nothing, the caller starts the shutdown."""
    client.ssh.stays_up = {"shutdown"}
    _timings(client, **{**BLOCKED_FAST, "confirm_window_s": 30, **changes})


def _phase(client, task_id, phase):
    task = {}
    for _ in range(400):
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["phase"] == phase:
            return task
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} is in phase {task.get('phase')!r}, not {phase!r}")


def _awaiting(client, device_id, **timings) -> dict:
    """Start a shutdown that a program blocks and wait until it asks the user.
    `timings` are set before it starts: a shutdown keeps the ones it began with."""
    _blocked_client(client, **timings)
    started = shutdown(client, device_id)
    assert started.status_code == 202
    return reaches(client, started.json()["id"], "awaiting_confirmation")


# ---------- the constants that tie to powerctl.ps1 ----------


def test_the_cancel_window_ends_before_the_countdown_does():
    # Once the countdown has run out Windows no longer takes `shutdown /a`.
    assert ABORT_WINDOW_S < SHUTDOWN_GRACE_S
    assert SHUTDOWN_GRACE_S - ABORT_WINDOW_S >= 3
    # What the user is told is shorter still, on purpose (see core/power.py).
    assert ABORT_WINDOW_DISPLAY_S < ABORT_WINDOW_S


def test_the_countdown_matches_the_one_in_powerctl():
    # powerctl.ps1 is the other half of the contract: a change on one side only
    # would make the cancel window wrong.
    from pathlib import Path

    script = (Path(__file__).parents[2] / "deploy" / "windows" / "powerctl.ps1").read_text(
        encoding="utf-8"
    )
    assert f"$ShutdownGraceSeconds = {SHUTDOWN_GRACE_S}" in script


def test_powerctl_keeps_its_file_format():
    # CLAUDE.md: UTF-8 with a BOM and CRLF line ends. Windows PowerShell 5.1 reads a
    # BOM-less file as ANSI and the Chinese comments and messages break.
    from pathlib import Path

    raw = (Path(__file__).parents[2] / "deploy" / "windows" / "powerctl.ps1").read_bytes()
    bom = bytes([0xEF, 0xBB, 0xBF])
    lf = bytes([10])
    crlf = bytes([13, 10])
    assert raw.startswith(bom)
    assert raw.count(lf) == raw.count(crlf)  # no line ends but CRLF


# ---------- a shutdown nothing blocks ----------


def test_a_shutdown_succeeds_when_the_device_goes_offline(power_client):
    device_id = desktop(power_client)
    response = shutdown(power_client, device_id)
    assert response.status_code == 202
    body = response.json()
    assert (body["action"], body["source"], body["requested_by"]) == (
        "shutdown",
        "web",
        "dev@example.com",
    )
    task = finished(power_client, body["id"])
    assert (task["status"], task["success_reason"], task["error_code"]) == (
        "succeeded",
        "probe_offline",
        None,
    )
    assert task["result_message"] == "設備已關機"
    assert power_client.ssh.actions == ["shutdown"]


def test_a_shutdown_is_written_to_the_audit_trail(power_client):
    device_id = desktop(power_client)
    task_id = shutdown(power_client, device_id).json()["id"]
    finished(power_client, task_id)
    (entry,) = audit(power_client, "shutdown_requested")
    assert (entry.actor, entry.subject) == ("dev@example.com", "DESKTOP")
    assert str(task_id) in entry.detail


def test_a_shutdown_sends_nothing_when_the_device_is_already_off(power_client):
    device_id = desktop(power_client)
    power_client.network.up = False
    task = finished(power_client, shutdown(power_client, device_id).json()["id"])
    assert (task["status"], task["success_reason"]) == ("succeeded", "already_offline")
    assert power_client.ssh.actions == []


def test_a_failed_ssh_run_fails_the_shutdown_without_leaking_its_output(power_client):
    device_id = desktop(power_client)
    power_client.ssh.result = SshResult(255, "", SECRET)
    task = finished(power_client, shutdown(power_client, device_id).json()["id"])
    assert (task["status"], task["error_code"]) == ("failed", "ssh_failed")
    assert SECRET not in str(task)
    assert power_client.ssh.actions == ["shutdown"]  # nothing was waited for after it


def test_a_timed_out_ssh_run_is_not_called_a_failure(power_client):
    device_id = desktop(power_client)
    power_client.ssh.result = SshResult(None, "", "ssh timed out", timed_out=True)
    task = finished(power_client, shutdown(power_client, device_id).json()["id"])
    assert (task["status"], task["error_code"]) == ("timeout", "ssh_timeout")
    assert "失敗" not in task["result_message"]


def test_a_second_request_gets_the_running_shutdown(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    first = shutdown(power_client, device_id)
    second = shutdown(power_client, device_id)
    assert (first.status_code, second.status_code) == (202, 200)
    assert second.json()["id"] == first.json()["id"]
    assert power_client.ssh.actions == ["shutdown"]
    assert len(audit(power_client, "shutdown_requested")) == 1
    abort(power_client, device_id)  # let it end
    finished(power_client, first.json()["id"])


# ---------- cancelling during the countdown ----------


def test_the_task_says_it_is_in_the_countdown_and_when_the_cancel_window_ends(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    task_id = shutdown(power_client, device_id).json()["id"]
    task = _phase(power_client, task_id, "countdown")
    assert task["status"] == "running"
    assert task["phase_until"] is not None
    abort(power_client, device_id)
    finished(power_client, task_id)


def test_a_cancel_during_the_countdown_ends_the_shutdown_as_cancelled(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    task_id = shutdown(power_client, device_id).json()["id"]
    _phase(power_client, task_id, "countdown")

    response = abort(power_client, device_id)
    assert response.status_code == 200
    assert response.json() == {"outcome": "aborted", "message": "已取消關機。"}

    task = finished(power_client, task_id)
    assert (task["status"], task["error_code"]) == ("cancelled", "aborted")
    assert power_client.ssh.actions == ["shutdown", "abort"]
    (entry,) = audit(power_client, "shutdown_aborted")
    assert (entry.actor, entry.subject, entry.detail) == ("dev@example.com", "DESKTOP", "aborted")


def test_a_cancel_that_comes_too_late_does_not_end_the_shutdown(power_client):
    # `shutdown /a` answers "nothing pending": the countdown is over and the
    # shutdown is under way. The task must not claim it was cancelled.
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    power_client.ssh.results["abort"] = SshResult(2, "nothing pending")
    task_id = shutdown(power_client, device_id).json()["id"]
    _phase(power_client, task_id, "countdown")

    body = abort(power_client, device_id).json()
    assert body["outcome"] == "nothing_pending"
    assert "已取消" not in body["message"]
    assert power_client.get(f"/api/tasks/{task_id}").json()["status"] == "running"

    power_client.network.up = False  # the shutdown goes through
    task = finished(power_client, task_id)
    assert (task["status"], task["success_reason"]) == ("succeeded", "probe_offline")


def test_a_failed_cancel_is_reported_without_ssh_output_and_changes_nothing(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    power_client.ssh.results["abort"] = SshResult(255, "", SECRET)
    task_id = shutdown(power_client, device_id).json()["id"]
    _phase(power_client, task_id, "countdown")

    response = abort(power_client, device_id)
    assert response.json()["outcome"] == "failed"
    assert SECRET not in response.text
    assert power_client.get(f"/api/tasks/{task_id}").json()["status"] == "running"
    assert audit(power_client, "shutdown_aborted")[0].detail == "failed"

    power_client.network.up = False
    finished(power_client, task_id)


def test_a_cancel_that_times_out_is_not_known_to_have_worked(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    power_client.ssh.results["abort"] = SshResult(None, "", "ssh timed out", timed_out=True)
    task_id = shutdown(power_client, device_id).json()["id"]
    _phase(power_client, task_id, "countdown")

    body = abort(power_client, device_id).json()
    assert body["outcome"] == "unknown"
    assert "無法確認" in body["message"]
    assert power_client.get(f"/api/tasks/{task_id}").json()["status"] == "running"

    power_client.network.up = False
    finished(power_client, task_id)


def test_a_cancel_sends_nothing_to_a_device_that_does_not_answer(power_client):
    device_id = desktop(power_client)
    power_client.network.up = False
    body = abort(power_client, device_id).json()
    assert body["outcome"] == "offline"
    assert power_client.ssh.actions == []
    assert audit(power_client, "shutdown_aborted")[0].detail == "offline"


def test_a_cancel_works_without_a_task_of_ours(power_client):
    # A shutdown started elsewhere (power_bot, the keyboard) is cancelled the same way.
    device_id = desktop(power_client)
    body = abort(power_client, device_id).json()
    assert body["outcome"] == "aborted"
    assert power_client.ssh.actions == ["abort"]
    assert power_client.get("/api/tasks").json()["tasks"] == []


# ---------- a program blocks the shutdown ----------


def test_a_blocked_shutdown_waits_for_the_user(power_client):
    device_id = desktop(power_client)
    task = _awaiting(power_client, device_id)
    assert task["phase"] == "blocked"
    assert task["phase_until"] is not None
    assert task["completed_at"] is None
    # Neutral: nothing on the desktop can block the shutdown (/t implies /f), so
    # it was cancelled there, or it is slow (P3-60).
    assert "仍在運作" in task["result_message"]
    assert "阻擋" not in task["result_message"]
    # The forced shutdown has not been sent: it only ever follows a confirmation.
    assert power_client.ssh.actions == ["shutdown"]


def test_the_device_is_held_while_the_user_decides(power_client):
    device_id = desktop(power_client)
    task = _awaiting(power_client, device_id)
    refused_wake = power_client.post(f"/api/devices/{device_id}/wake", headers=WRITE)
    refused_sleep = sleep(power_client, device_id)
    again = shutdown(power_client, device_id)
    assert refused_wake.status_code == 409
    assert "關機" in refused_wake.json()["detail"]
    assert refused_sleep.status_code == 409
    assert "關機" in refused_sleep.json()["detail"]
    # The same shutdown, not a second one.
    assert (again.status_code, again.json()["id"]) == (200, task["id"])
    assert power_client.ssh.actions == ["shutdown"]


def test_a_confirmed_force_shuts_the_device_down(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)

    response = force(power_client, device_id)
    assert response.status_code == 202
    assert response.json()["id"] == awaiting["id"]

    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["success_reason"]) == ("succeeded", "probe_offline")
    assert task["result_message"] == "設備已強制關機"
    assert power_client.ssh.actions == ["shutdown", "shutdown-force"]
    (entry,) = audit(power_client, "shutdown_forced")
    assert (entry.actor, entry.subject) == ("dev@example.com", "DESKTOP")
    assert str(awaiting["id"]) in entry.detail


def test_a_second_confirmation_finds_nothing_to_confirm(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    assert force(power_client, device_id).status_code == 202
    second = force(power_client, device_id)
    assert second.status_code == 409
    finished(power_client, awaiting["id"])
    assert power_client.ssh.actions.count("shutdown-force") == 1
    assert len(audit(power_client, "shutdown_forced")) == 1


def test_a_forced_shutdown_that_cannot_be_sent_fails_without_ssh_output(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    power_client.ssh.results["shutdown-force"] = SshResult(255, "", SECRET)
    force(power_client, device_id)
    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["error_code"]) == ("failed", "ssh_failed")
    assert SECRET not in str(task)


def test_a_forced_shutdown_the_device_ignores_is_reported(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id, force_timeout_s=0.1)
    power_client.ssh.stays_up = {"shutdown", "shutdown-force"}
    force(power_client, device_id)
    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["error_code"]) == ("failed", "blocked_by_app")


def test_a_cancel_while_a_program_blocks_it_ends_the_shutdown(power_client):
    # With a program blocking it `shutdown /a` can still work (bot.py says the same).
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    assert abort(power_client, device_id).json()["outcome"] == "aborted"
    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["error_code"]) == ("cancelled", "aborted")
    assert "shutdown-force" not in power_client.ssh.actions
    # And a confirmation now finds nothing.
    assert force(power_client, device_id).status_code == 409


def test_an_unconfirmed_shutdown_is_given_up_and_the_device_left_alone(power_client):
    device_id = desktop(power_client)
    _blocked_client(power_client, confirm_window_s=0.2)
    task_id = shutdown(power_client, device_id).json()["id"]
    task = finished(power_client, task_id)
    assert (task["status"], task["error_code"]) == ("failed", "confirmation_expired")
    assert "仍在運作" in task["result_message"]
    assert power_client.ssh.actions == ["shutdown"]
    # Too late to confirm; the device is free again for another task.
    assert force(power_client, device_id).status_code == 409
    assert sleep(power_client, device_id).status_code == 202


def test_an_expired_confirmation_is_closed_in_a_single_step(power_client):
    # Closing the task and the sentence that says why are one write. Done in two,
    # the dashboard could show "failed" next to the old "waiting for confirmation"
    # sentence for a moment (it did, under load: found by a flaky test).
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)  # the runner is still waiting (30 s)
    assert power_client.app.state.power._forced_confirmed(awaiting["id"]) is False
    with power_client.app.state.session_factory() as session:
        task = session.get(Task, awaiting["id"])
        assert (task.status, task.error_code, task.result_message) == (
            "failed",
            "confirmation_expired",
            EXPIRED_MESSAGE,
        )
        assert task.completed_at is not None


# ---------- a forced shutdown never follows anything but a confirmation ----------


def test_force_is_refused_while_the_countdown_runs(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    task_id = shutdown(power_client, device_id).json()["id"]
    _phase(power_client, task_id, "countdown")
    assert force(power_client, device_id).status_code == 409
    assert "shutdown-force" not in power_client.ssh.actions
    abort(power_client, device_id)
    finished(power_client, task_id)


def test_force_is_refused_without_a_shutdown(power_client):
    device_id = desktop(power_client)
    assert force(power_client, device_id).status_code == 409
    assert power_client.ssh.actions == []


def test_force_is_refused_for_a_shutdown_that_has_ended(power_client):
    device_id = desktop(power_client)
    finished(power_client, shutdown(power_client, device_id).json()["id"])
    assert force(power_client, device_id).status_code == 409
    assert "shutdown-force" not in power_client.ssh.actions


def test_a_task_that_was_closed_meanwhile_is_never_forced(power_client):
    # The runner decides from the database, not from a signal: a task that is no
    # longer waiting must not lead to `shutdown-force`.
    device_id = desktop(power_client)
    _blocked_client(power_client, confirm_window_s=0.3)
    task_id = shutdown(power_client, device_id).json()["id"]
    reaches(power_client, task_id, "awaiting_confirmation")
    with power_client.app.state.session_factory.begin() as session:
        task = session.get(Task, task_id)
        task.status = "failed"
        task.error_code = "interrupted"
    # The runner has gone through the end of the time to decide (0.3 s) and
    # ended; only then is "never forced" a statement about what it did.
    _runner_done(power_client, task_id)
    assert "shutdown-force" not in power_client.ssh.actions
    with power_client.app.state.session_factory() as session:
        assert session.get(Task, task_id).status == "failed"


def _bare_run() -> power_module._Run:
    return power_module._Run(
        task_id=1,
        device_id=1,
        action="shutdown",
        name="DESKTOP",
        target=None,  # type: ignore[arg-type]
    )


def test_end_abort_waits_for_the_lock(power_client):
    # Deterministic: with the lock held elsewhere, the count must not move.
    power = power_client.app.state.power
    run = _bare_run()
    run.aborts_in_flight = 1
    finished_ = threading.Event()
    outcome = []

    def end():
        outcome.append(power._end_abort(run, took_effect=True))
        finished_.set()

    with power._create_lock:
        worker = threading.Thread(target=end)
        worker.start()
        assert not finished_.wait(0.3)  # blocked on the lock
        assert run.aborts_in_flight == 1 and not run.cancelled
    assert finished_.wait(10)
    worker.join(10)
    assert (run.aborts_in_flight, run.cancelled, outcome) == (0, True, [True])


def test_concurrent_abort_completions_keep_the_count_consistent(power_client):
    power = power_client.app.state.power
    run = _bare_run()
    count = 400
    run.aborts_in_flight = count
    wakes = []
    start = threading.Barrier(8)

    def end_many():
        start.wait(10)
        for _ in range(count // 8):
            # Yield inside the read-modify-write window if it were unlocked.
            wakes.append(power._end_abort(run, took_effect=True))

    original_sleep_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=end_many) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
    finally:
        sys.setswitchinterval(original_sleep_interval)

    assert run.aborts_in_flight == 0
    assert run.cancelled
    # Exactly one completion is told to wake the runner.
    assert wakes.count(True) == 1 and len(wakes) == count


def test_end_abort_that_did_not_take_effect_changes_only_the_count(power_client):
    power = power_client.app.state.power
    run = _bare_run()
    run.aborts_in_flight = 2
    assert power._end_abort(run, took_effect=False) is False
    assert (run.aborts_in_flight, run.cancelled) == (1, False)


def test_a_restart_closes_a_shutdown_that_was_waiting(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    assert power_client.app.state.power.fail_interrupted() == 1
    task = power_client.get(f"/api/tasks/{awaiting['id']}").json()
    assert (task["status"], task["error_code"]) == ("failed", "interrupted")
    # Nothing is left to confirm.
    assert force(power_client, device_id).status_code == 409


# ---------- one remote task per device ----------


def test_a_shutdown_is_refused_while_a_wake_runs(power_client):
    device_id = desktop(power_client)
    power_client.network.up = False
    wake = power_client.post(f"/api/devices/{device_id}/wake", headers=WRITE)
    assert wake.status_code == 202
    refused = shutdown(power_client, device_id)
    assert refused.status_code == 409
    assert "喚醒" in refused.json()["detail"]
    assert power_client.ssh.actions == []
    power_client.network.up = True
    finished(power_client, wake.json()["id"])


def test_a_wake_is_refused_while_a_shutdown_runs(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    task_id = shutdown(power_client, device_id).json()["id"]
    refused = power_client.post(f"/api/devices/{device_id}/wake", headers=WRITE)
    assert refused.status_code == 409
    assert "關機" in refused.json()["detail"]
    abort(power_client, device_id)
    finished(power_client, task_id)


def test_the_device_can_be_woken_after_a_shutdown(power_client):
    device_id = desktop(power_client)
    finished(power_client, shutdown(power_client, device_id).json()["id"])
    # It is off now, as the fake network has it.
    wake = power_client.post(f"/api/devices/{device_id}/wake", headers=WRITE)
    assert wake.status_code == 202
    power_client.network.up = True
    finished(power_client, wake.json()["id"])


def test_a_device_with_a_running_shutdown_cannot_be_deleted(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    task_id = shutdown(power_client, device_id).json()["id"]
    response = power_client.delete(
        f"/api/settings/devices/{device_id}", params={"confirm_name": "DESKTOP"}, headers=WRITE
    )
    assert response.status_code == 409
    abort(power_client, device_id)
    finished(power_client, task_id)


# ---------- what is refused ----------


@pytest.mark.parametrize("call", [shutdown, abort, force])
@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"power_control": "none"}, "沒有設定 SSH 電源控制通道"),
        ({"ssh_user": None}, "SSH 使用者"),
        ({"enabled": False}, "沒有納入監控"),
        ({"is_server": True, "power_control": "ssh"}, "DeviceHub 伺服器本身"),
    ],
)
def test_nothing_is_sent_to_a_device_that_is_not_set_up(power_client, call, fields, reason):
    device_id = desktop(power_client, **fields)
    response = call(power_client, device_id)
    assert response.status_code == 409
    assert reason in response.json()["detail"]
    assert power_client.ssh.calls == []


def test_a_shutdown_needs_a_probe_port_but_a_cancel_does_not(power_client):
    # The shutdown has to see the device go offline; the cancel only sends a command.
    device_id = desktop(power_client, probe_port=None)
    refused = shutdown(power_client, device_id)
    assert refused.status_code == 409
    assert "探測埠" in refused.json()["detail"]
    assert abort(power_client, device_id).status_code == 200
    assert power_client.ssh.actions == ["abort"]


@pytest.mark.parametrize("call", [shutdown, abort, force])
def test_an_unknown_device_is_404(power_client, call):
    assert call(power_client, 999).status_code == 404


@pytest.mark.parametrize("path", ["shutdown", "shutdown/abort", "shutdown/force"])
def test_the_routes_need_the_csrf_header(power_client, path):
    device_id = desktop(power_client)
    assert power_client.post(f"/api/devices/{device_id}/{path}").status_code == 403
    assert power_client.ssh.calls == []


def test_the_shutdown_task_is_listed_with_its_phase(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    (listed,) = [
        t for t in power_client.get("/api/tasks").json()["tasks"] if t["id"] == awaiting["id"]
    ]
    assert (listed["action"], listed["status"], listed["phase"]) == (
        "shutdown",
        "awaiting_confirmation",
        "blocked",
    )
    with power_client.app.state.session_factory() as session:
        assert session.scalar(select(Task.action).where(Task.id == awaiting["id"])) == "shutdown"
    abort(power_client, device_id)
    finished(power_client, awaiting["id"])


# ---------- helpers for the tests below ----------


def _until(condition, what: str) -> None:
    for _ in range(500):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError(f"never happened: {what}")


def _runner_done(client, task_id) -> None:
    power = client.app.state.power
    _until(lambda: task_id not in power._running_ids, f"runner of task {task_id} ended")


def _row(client, task_id) -> Task:
    with client.app.state.session_factory() as session:
        return session.get(Task, task_id)


def _settings_body(client, device_id, **changes) -> dict:
    (row,) = [
        d for d in client.get("/api/settings/devices").json()["devices"] if d["id"] == device_id
    ]
    body = {
        k: v
        for k, v in row.items()
        if k not in ("id", "takes_agent_token", "probe_target", "created_at", "updated_at")
    }
    return {**body, **changes}


def _put(client, device_id, **changes):
    body = _settings_body(client, device_id, **changes)
    return client.put(f"/api/settings/devices/{device_id}", json=body, headers=WRITE)


# ---------- offline only after the cancel window (P2-7) ----------


def _waiting(client, device_id) -> int:
    """A shutdown past its cancel window, waiting for the device to go."""
    client.ssh.stays_up = {"shutdown"}
    _timings(client, abort_window_s=0.05, shutdown_timeout_s=30)
    task_id = shutdown(client, device_id).json()["id"]
    _phase(client, task_id, "waiting")
    return task_id


def test_a_shutdown_that_goes_offline_after_the_cancel_window_succeeds(power_client):
    # The usual way on the real desktop: the countdown takes 20 s, the cancel
    # window ends at 17, and the device goes offline in phase 2.
    device_id = desktop(power_client)
    task_id = _waiting(power_client, device_id)
    power_client.network.up = False
    task = finished(power_client, task_id)
    assert (task["status"], task["success_reason"], task["error_code"]) == (
        "succeeded",
        "probe_offline",
        None,
    )
    assert task["result_message"] == "設備已關機"
    assert power_client.ssh.actions == ["shutdown"]


def test_a_cancel_while_waiting_for_the_device_ends_the_shutdown(power_client):
    device_id = desktop(power_client)
    task_id = _waiting(power_client, device_id)
    assert abort(power_client, device_id).json()["outcome"] == "aborted"
    task = finished(power_client, task_id)
    assert (task["status"], task["error_code"], task["result_message"]) == (
        "cancelled",
        "aborted",
        "已取消關機",
    )
    assert power_client.ssh.actions == ["shutdown", "abort"]


def test_a_too_late_cancel_while_waiting_lets_the_shutdown_go_on(power_client):
    device_id = desktop(power_client)
    task_id = _waiting(power_client, device_id)
    power_client.ssh.results["abort"] = SshResult(2, "nothing pending")
    body = abort(power_client, device_id).json()
    assert body["outcome"] == "nothing_pending"
    assert "放棄" not in body["message"]
    assert _row(power_client, task_id).status == "running"
    power_client.network.up = False
    assert finished(power_client, task_id)["status"] == "succeeded"


# ---------- giving up while the user decides (P2-1) ----------


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (SshResult(0, "ok"), "aborted"),
        # The usual case: the countdown is over, the device was kept on.
        (SshResult(2, "nothing pending"), "nothing_pending"),
        (SshResult(255, "", SECRET), "failed"),
        (SshResult(None, "", "ssh timed out", timed_out=True), "unknown"),
    ],
)
def test_giving_up_ends_the_shutdown_whatever_the_device_answers(power_client, answer, outcome):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    power_client.ssh.results["abort"] = answer

    response = abort(power_client, device_id)
    assert response.json()["outcome"] == outcome
    assert response.json()["message"].startswith("已放棄關機")
    assert SECRET not in response.text

    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["error_code"], task["result_message"]) == (
        "cancelled",
        "aborted",
        ABANDONED_MESSAGE,
    )
    # Nothing to force any more, and the device is free again.
    assert force(power_client, device_id).status_code == 409
    assert "shutdown-force" not in power_client.ssh.actions
    (entry,) = audit(power_client, "shutdown_aborted")
    assert entry.detail.startswith(outcome)
    assert f"放棄任務 #{awaiting['id']}" in entry.detail
    _runner_done(power_client, awaiting["id"])
    power_client.network.up = False
    assert sleep(power_client, device_id).status_code == 202


# ---------- a cancel and a forced shutdown at the same time (P2-3, P2-4) ----------


def test_a_forced_shutdown_is_refused_while_a_cancel_is_answered(power_client):
    # The cancel starts while the task waits for the device, so it is an
    # ordinary one; the runner asks the user meanwhile. Until the device has
    # answered the cancel, a confirmation must not be taken.
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    _timings(power_client, abort_window_s=0.05, shutdown_timeout_s=0.5, confirm_window_s=30)
    task_id = shutdown(power_client, device_id).json()["id"]
    _phase(power_client, task_id, "waiting")
    power_client.ssh.results["abort"] = SshResult(2, "nothing pending")
    power_client.ssh.release.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(abort, power_client, device_id)
        _until(lambda: "abort" in power_client.ssh.actions, "abort sent")
        reaches(power_client, task_id, "awaiting_confirmation")
        refused = force(power_client, device_id)
        power_client.ssh.release.set()
        answered = pending.result(timeout=10).json()
    assert refused.status_code == 409
    assert refused.json()["detail"] == CANCEL_UNDER_WAY
    assert answered["outcome"] == "nothing_pending"
    # Answered: the user may decide now.
    assert force(power_client, device_id).status_code == 202
    task = finished(power_client, task_id)
    assert (task["status"], task["result_message"]) == ("succeeded", "設備已強制關機")


def test_a_cancel_given_while_the_user_decides_beats_a_confirmation(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    power_client.ssh.release.clear()  # the device takes its time to answer the cancel
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(abort, power_client, device_id)
        _until(lambda: "abort" in power_client.ssh.actions, "abort sent")
        refused = force(power_client, device_id)
        power_client.ssh.release.set()
        answered = pending.result(timeout=10).json()
    assert refused.status_code == 409
    assert answered["outcome"] == "aborted"
    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["result_message"]) == ("cancelled", ABANDONED_MESSAGE)
    assert "shutdown-force" not in power_client.ssh.actions
    assert audit(power_client, "shutdown_forced") == []


def test_a_cancel_after_the_confirmation_but_before_the_forced_shutdown_wins(power_client):
    # The runner is held between "confirmed" and sending shutdown-force; a cancel
    # then gives the shutdown up and the forced shutdown never goes out.
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    power = power_client.app.state.power
    confirmed = threading.Event()
    go_on = threading.Event()
    real = power._forced_confirmed

    def held(task_id, run=None):
        answer = real(task_id, run)
        confirmed.set()
        go_on.wait(10)
        return answer

    power._forced_confirmed = held
    assert force(power_client, device_id).status_code == 202
    assert confirmed.wait(10)
    body = abort(power_client, device_id).json()
    go_on.set()
    assert body["message"].startswith("已放棄關機")
    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["result_message"]) == ("cancelled", ABANDONED_MESSAGE)
    assert "shutdown-force" not in power_client.ssh.actions


def test_a_cancel_during_the_forced_shutdown_ends_it_as_cancelled(power_client):
    # `shutdown /s /f /t 3` can still be cancelled; the task must say so at once,
    # not wait out the force timeout and call it failed.
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id, force_timeout_s=60)
    power_client.ssh.stays_up = {"shutdown", "shutdown-force"}
    assert force(power_client, device_id).status_code == 202
    _until(lambda: "shutdown-force" in power_client.ssh.actions, "forced shutdown sent")
    body = abort(power_client, device_id).json()
    assert body == {"outcome": "aborted", "message": "已取消關機。"}
    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["error_code"], task["result_message"]) == (
        "cancelled",
        "aborted",
        "已取消關機",
    )


def test_a_confirmation_and_the_end_of_the_time_to_decide_never_both_happen(
    power_client, monkeypatch
):
    # Deterministic: the confirmation is held between reading the task and
    # writing it, and the expiry check runs right then. With the lock the expiry
    # waits and finds the task confirmed; without it both would happen.
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    power = power_client.app.state.power
    inside = threading.Event()
    go_on = threading.Event()
    real_utcnow = power_module.utcnow

    def held_utcnow():
        if threading.current_thread().name == "confirm":
            inside.set()
            go_on.wait(10)
        return real_utcnow()

    monkeypatch.setattr(power_module, "utcnow", held_utcnow)
    results = {}

    def confirm():
        try:
            results["confirmed"] = power._accept_force(device_id, DEV_USER) is not None
        except PowerUnavailable:
            results["confirmed"] = False

    def expire():
        results["expired"] = not power._forced_confirmed(awaiting["id"])

    confirming = threading.Thread(target=confirm, name="confirm")
    confirming.start()
    assert inside.wait(10)
    expiring = threading.Thread(target=expire, name="expire")
    expiring.start()
    expiring.join(0.3)  # with the lock, it is still waiting here
    go_on.set()
    confirming.join(10)
    expiring.join(10)

    assert results["confirmed"] != results["expired"]
    assert _row(power_client, awaiting["id"]).status == (
        "running" if results["confirmed"] else "failed"
    )


# ---------- the target is the one the task started with (P2-2) ----------


@pytest.mark.parametrize(
    "change",
    [
        {"lan_ip": "192.168.0.200"},
        {"probe_port": 3389},
        {"power_control": "none", "ssh_user": None},
        {"ssh_user": "someone_else"},
        {"enabled": False},
        {"network_location": "remote", "tailscale_address": "desktop.tail1234.ts.net"},
    ],
)
def test_power_settings_cannot_change_while_a_shutdown_runs(power_client, change):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    task_id = shutdown(power_client, device_id).json()["id"]
    response = _put(power_client, device_id, **change)
    assert response.status_code == 409
    assert "關機" in response.json()["detail"]
    with power_client.app.state.session_factory() as session:
        device = session.get(Device, device_id)
        assert (device.lan_ip, device.probe_port, device.power_control, device.enabled) == (
            "192.168.0.123",
            22,
            "ssh",
            True,
        )
    assert audit(power_client, "device_updated") == []
    abort(power_client, device_id)
    finished(power_client, task_id)
    # Once it is over the change goes through.
    _runner_done(power_client, task_id)
    assert _put(power_client, device_id, **change).status_code == 200


def test_other_settings_can_change_while_a_shutdown_runs(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    task_id = shutdown(power_client, device_id).json()["id"]
    assert _put(power_client, device_id, name="DESKTOP-2", rdp_port=3390).status_code == 200
    abort(power_client, device_id)
    finished(power_client, task_id)
    # The audit trail has the name it has now.
    assert audit(power_client, "shutdown_aborted")[0].subject == "DESKTOP-2"


def test_power_settings_cannot_change_while_a_sleep_runs(power_client):
    device_id = desktop(power_client)
    power_client.ssh.release.clear()
    task_id = sleep(power_client, device_id).json()["id"]
    response = _put(power_client, device_id, lan_ip="192.168.0.200")
    power_client.ssh.release.set()
    assert response.status_code == 409
    assert "睡眠" in response.json()["detail"]
    finished(power_client, task_id)


def test_a_cancel_goes_where_the_shutdown_went(power_client):
    # Changed behind the API's back (an old row, the CLI): the running task still
    # cancels on the machine it shut down, and is not refused for it.
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    task_id = shutdown(power_client, device_id).json()["id"]
    _phase(power_client, task_id, "countdown")
    with power_client.app.state.session_factory.begin() as session:
        device = session.get(Device, device_id)
        device.lan_ip = "192.168.0.200"
        device.power_control = "none"
    assert abort(power_client, device_id).json()["outcome"] == "aborted"
    assert power_client.ssh.calls[-1] == ("kevin", "192.168.0.123", "abort")
    assert finished(power_client, task_id)["status"] == "cancelled"


def test_a_forced_shutdown_goes_where_the_shutdown_went(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    with power_client.app.state.session_factory.begin() as session:
        session.get(Device, device_id).lan_ip = "192.168.0.200"
    assert force(power_client, device_id).status_code == 202
    assert finished(power_client, awaiting["id"])["status"] == "succeeded"
    assert power_client.ssh.calls[-1] == ("kevin", "192.168.0.123", "shutdown-force")


# ---------- still probing while the user decides (P3-3) ----------


def test_a_device_that_goes_off_while_the_user_decides_has_shut_down(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    assert awaiting["result_message"] == BLOCKED_MESSAGE
    power_client.network.up = False
    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["success_reason"], task["result_message"]) == (
        "succeeded",
        "probe_offline",
        "設備已關機",
    )
    assert force(power_client, device_id).status_code == 409
    assert "shutdown-force" not in power_client.ssh.actions


# ---------- the edges of a task's end (P3-1) ----------


def test_force_is_refused_for_a_waiting_task_that_nothing_runs(power_client):
    # Its runner is gone (its result could not be written): a confirmation would
    # put it back to "forcing" with nothing to send the forced shutdown.
    device_id = desktop(power_client)
    now = utcnow()
    with power_client.app.state.session_factory.begin() as session:
        task = Task(
            device_id=device_id,
            action="shutdown",
            source="web",
            requested_by=DEV_USER,
            status="awaiting_confirmation",
            requested_at=now,
            started_at=now,
            deadline_at=now + timedelta(seconds=300),
        )
        session.add(task)
        session.flush()
        task_id = task.id
    assert force(power_client, device_id).status_code == 409
    assert _row(power_client, task_id).status == "awaiting_confirmation"
    assert audit(power_client, "shutdown_forced") == []
    assert power_client.ssh.calls == []


def test_force_is_refused_once_the_time_to_decide_is_over(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)
    with power_client.app.state.session_factory.begin() as session:
        session.get(Task, awaiting["id"]).deadline_at = utcnow() - timedelta(seconds=1)
    assert force(power_client, device_id).status_code == 409
    assert audit(power_client, "shutdown_forced") == []
    abort(power_client, device_id)
    finished(power_client, awaiting["id"])


def test_a_task_closed_from_outside_keeps_its_first_ending(power_client):
    device_id = desktop(power_client)
    power_client.ssh.stays_up = {"shutdown"}
    task_id = shutdown(power_client, device_id).json()["id"]
    _phase(power_client, task_id, "countdown")
    with power_client.app.state.session_factory.begin() as session:
        task = session.get(Task, task_id)
        task.status = "failed"
        task.error_code = "interrupted"
    # The runner ends as cancelled, but must not write that over "interrupted".
    assert abort(power_client, device_id).json()["outcome"] == "aborted"
    _runner_done(power_client, task_id)
    row = _row(power_client, task_id)
    assert (row.status, row.error_code) == ("failed", "interrupted")


def test_a_shutdown_whose_result_was_lost_frees_the_device_at_once(power_client):
    from sqlalchemy.exc import OperationalError

    device_id = desktop(power_client)
    power = power_client.app.state.power

    def broken(task_id, outcome):
        raise OperationalError("UPDATE tasks", {}, Exception("database is locked"))

    power._write_outcome = broken
    power.finish_retry_delays = (0, 0)
    task_id = shutdown(power_client, device_id).json()["id"]
    _runner_done(power_client, task_id)
    # Still "running" in the database, well before its deadline.
    row = _row(power_client, task_id)
    assert row.status == "running"
    assert row.deadline_at > utcnow()

    del power._write_outcome  # the database works again
    # Not held until that deadline: nothing will ever finish it.
    assert sleep(power_client, device_id).status_code == 202
    row = _row(power_client, task_id)
    assert (row.status, row.error_code) == ("failed", "interrupted")


# ---------- a request cut off half way (P3-4) ----------


def test_a_shutdown_whose_request_is_cancelled_still_runs(power_client):
    device_id = desktop(power_client)
    power = power_client.app.state.power
    gate = threading.Event()
    real = power._create

    def slow_create(*args):
        gate.wait(10)
        return real(*args)

    power._create = slow_create

    async def request_then_cancel():
        request = asyncio.ensure_future(power.request_shutdown(device_id, DEV_USER, "web"))
        await asyncio.sleep(0.1)  # in the database step by now
        request.cancel()
        gate.set()
        with contextlib.suppress(asyncio.CancelledError):
            await request

    power_client.portal.call(request_then_cancel)
    _until(lambda: power_client.get("/api/tasks").json()["tasks"], "task created")
    (task,) = power_client.get("/api/tasks").json()["tasks"]
    # Created means run: not left "running" with no runner.
    assert finished(power_client, task["id"])["status"] == "succeeded"


def test_a_confirmation_whose_request_is_cancelled_still_forces(power_client):
    device_id = desktop(power_client)
    awaiting = _awaiting(power_client, device_id)  # 30 s to decide
    power = power_client.app.state.power
    gate = threading.Event()
    real = power._accept_force

    def slow_accept(*args):
        gate.wait(10)
        return real(*args)

    power._accept_force = slow_accept

    async def confirm_then_cancel():
        request = asyncio.ensure_future(power.confirm_force(device_id, DEV_USER))
        await asyncio.sleep(0.1)
        request.cancel()
        gate.set()
        with contextlib.suppress(asyncio.CancelledError):
            await request

    power_client.portal.call(confirm_then_cancel)
    # At once, not when the 30 s to decide are over.
    task = finished(power_client, awaiting["id"])
    assert (task["status"], task["result_message"]) == ("succeeded", "設備已強制關機")


# ---------- a cancel before the shutdown command goes out ----------


def test_a_cancel_before_the_shutdown_goes_out_gives_it_up(power_client):
    # The user changes their mind at once, while the server still checks that
    # the device is up: the device has nothing to cancel yet ("nothing
    # pending"), and the shutdown must then not be sent after all.
    device_id = desktop(power_client)
    network = power_client.network
    gate = threading.Event()
    held = []

    async def first_probe_held(host, port, timeout):
        if not held:
            held.append(True)
            while not gate.is_set():
                await asyncio.sleep(0.01)
        return await network.probe(host, port, timeout)

    power_client.app.state.power.probe = first_probe_held
    power_client.ssh.results["abort"] = SshResult(2, "nothing pending")
    task_id = shutdown(power_client, device_id).json()["id"]
    _until(lambda: held, "the runner's first probe")
    body = abort(power_client, device_id).json()
    gate.set()
    assert body["outcome"] == "nothing_pending"
    assert body["message"].startswith("已放棄關機")
    task = finished(power_client, task_id)
    assert (task["status"], task["error_code"], task["result_message"]) == (
        "cancelled",
        "aborted",
        NOT_SENT_MESSAGE,
    )
    assert power_client.ssh.actions == ["abort"]


# ---------- waits and deadlines (P3-1) ----------


def test_waiting_for_a_signal_leaves_no_waiter_behind(power_client):
    power = power_client.app.state.power

    async def wait():
        first, second = asyncio.Event(), asyncio.Event()
        asyncio.get_running_loop().call_later(0.01, first.set)
        await power._wait_any([first, second], 5)
        return [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]

    # On a loop of its own, so the server's own tasks are not counted.
    assert asyncio.run(wait()) == []


@pytest.mark.parametrize("interval", [3, 10])
def test_a_task_is_given_time_for_every_step_before_its_deadline(tmp_path, interval):
    # Each wait for the device can run one probe and one pause past its own
    # end; a deadline shorter than the steps would let close_abandoned() take a
    # task whose runner is merely slow.
    key = tmp_path / "id_power"
    key.write_text("x")
    settings = make_settings(tmp_path, ssh_key_path=key, power_probe_interval_s=interval)
    power = PowerService(SimpleNamespace(settings=settings))
    timings = power.timings
    probe, ssh = settings.probe_timeout_s, settings.ssh_timeout_s
    last_round = probe + interval

    sleep_steps = probe + ssh + settings.sleep_timeout_s + last_round
    shutdown_steps = (
        probe
        + ssh
        + timings.abort_window_s
        + last_round
        + timings.shutdown_timeout_s
        + last_round
        # Entering the confirmation is a database step that waits out a locked database.
        + sum(power.finish_retry_delays)
    )
    force_steps = ssh + timings.force_timeout_s + last_round
    assert power._budget_s("sleep") > sleep_steps
    assert power._budget_s("shutdown") > shutdown_steps
    assert power._force_budget_s() > force_steps
