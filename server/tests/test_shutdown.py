"""Shutdown over SSH: the countdown, cancelling it, a program blocking it, and the
forced shutdown the user has to confirm (plan 6.2, 14.3).

The device and ssh are fakes (power_fakes.py): a fake LAN that answers probes and
a fake ssh that records what was sent. A scripted `stays_up` makes a program
"block" the shutdown.
"""

import time
from dataclasses import replace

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

from app.core.power import (
    ABORT_WINDOW_DISPLAY_S,
    ABORT_WINDOW_S,
    EXPIRED_MESSAGE,
    SHUTDOWN_GRACE_S,
)
from app.core.powerlogic import SshResult
from app.models import Task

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

    script = (Path(__file__).parents[2] / "power_bot" / "powerctl.ps1").read_text(encoding="utf-8")
    assert f"$ShutdownGraceSeconds = {SHUTDOWN_GRACE_S}" in script


def test_powerctl_keeps_its_file_format():
    # CLAUDE.md: UTF-8 with a BOM and CRLF line ends. Windows PowerShell 5.1 reads a
    # BOM-less file as ANSI and the Chinese comments and messages break.
    from pathlib import Path

    raw = (Path(__file__).parents[2] / "power_bot" / "powerctl.ps1").read_bytes()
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
    assert "阻擋" in task["result_message"]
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
    time.sleep(0.6)
    assert "shutdown-force" not in power_client.ssh.actions
    with power_client.app.state.session_factory() as session:
        assert session.get(Task, task_id).status == "failed"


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
