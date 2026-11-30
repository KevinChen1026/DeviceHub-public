"""Power actions over SSH (plan 6.2, 11.3).

DeviceHub runs `ssh` against a device whose authorized_keys line for our key
forces `powerctl.ps1`; that dispatcher reads the action from the command line
and accepts only its own whitelist. Two walls, then: the server sends nothing
but the constants below, and the device refuses anything else.

* The action is one of ACTIONS, never text from a user or from the database.
* `ssh` is started from an argument list (no shell); the user name and host
  come from validated device settings and are checked again before use.
* What ssh prints on failure (addresses, paths, key fingerprints) goes to the
  server log only. Task records and API answers carry fixed sentences.

Ported from power_bot: run_ssh(), wait_until_offline(), the sleep flow and the
shutdown flow (countdown, cancel window, a program blocking it, the forced
shutdown the user has to confirm).

A shutdown is one task from request to end. Its `phase` says where it is:
countdown (the cancel window is open), waiting (past it, waiting for the device
to go offline), blocked (a program stopped it: status awaiting_confirmation,
the user may force it or give up) and forcing. Cancelling and forcing come from
the API as signals to the running task.
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select

from app.config import Settings
from app.core.audit import (
    AUDIT_POWER_CHECK,
    AUDIT_SHUTDOWN_ABORTED,
    AUDIT_SHUTDOWN_FORCED,
    AUDIT_SHUTDOWN_REQUESTED,
    AUDIT_SLEEP_REQUESTED,
    record,
)
from app.core.monitor import probe_host as monitor_probe_host
from app.core.monitor import tcp_probe
from app.core.powerlogic import (
    AbortOutcome,
    OfflineTracker,
    SshResult,
    abort_message,
    failure_message,
    interpret_abort,
)
from app.core.taskguard import Outcome, TaskGuard, TaskRecorder, action_label
from app.core.timeutil import utcnow
from app.models import (
    ACTION_SHUTDOWN,
    ACTION_SLEEP,
    POWER_CONTROL_SSH,
    SSH_USER,
    TASK_AWAITING_CONFIRMATION,
    TASK_CANCELLED,
    TASK_FAILED,
    TASK_RUNNING,
    TASK_SUCCEEDED,
    TASK_TIMEOUT,
    Device,
    Task,
)

log = logging.getLogger(__name__)

# Whitelist of actions: exactly the ones powerctl.ps1 knows.
CMD_PING = "ping"
CMD_SLEEP = "sleep"
CMD_SHUTDOWN = "shutdown"
CMD_SHUTDOWN_FORCE = "shutdown-force"
CMD_ABORT = "abort"
ACTIONS = frozenset({CMD_PING, CMD_SLEEP, CMD_SHUTDOWN, CMD_SHUTDOWN_FORCE, CMD_ABORT})

# The countdown powerctl.ps1 gives a graceful shutdown ($ShutdownGraceSeconds).
# These must stay in step with that script (plan 6.2).
SHUTDOWN_GRACE_S = 20
# How long a cancel is really accepted. Clearly below the countdown: once it has
# run out Windows no longer takes `shutdown /a`, and the ssh round trip takes a
# second or two, so 3 s are left for it.
ABORT_WINDOW_S = SHUTDOWN_GRACE_S - 3
# What the user is told. Deliberately less than ABORT_WINDOW_S, so the second or
# two between the click and the command reaching the device has room. Do not
# "fix" the difference.
ABORT_WINDOW_DISPLAY_S = 15

# The control-channel check answers within a few seconds or not at all.
CHECK_TIMEOUT_S = 15.0
# Extra time a task is given beyond its own steps before it counts as abandoned.
DEADLINE_SLACK_S = 10.0

REASON_ALREADY_OFFLINE = "already_offline"
REASON_PROBE_OFFLINE = "probe_offline"

ERROR_SSH_FAILED = "ssh_failed"
ERROR_SSH_TIMEOUT = "ssh_timeout"
ERROR_BLOCKED_BY_APP = "blocked_by_app"
ERROR_ABORTED = "aborted"
ERROR_CONFIRMATION_EXPIRED = "confirmation_expired"
ERROR_INTERNAL = "internal_error"

PHASE_COUNTDOWN = "countdown"
PHASE_WAITING = "waiting"
PHASE_BLOCKED = "blocked"
PHASE_FORCING = "forcing"

OFFLINE = "offline"
ABORTED = "aborted"
TIMEOUT = "timeout"

# What the task says while a program blocks the shutdown and the user decides.
BLOCKED_MESSAGE = "關機被程式阻擋（可能有未存檔的檔案），等待確認是否強制關機"
# What the task says once the time to confirm has run out.
EXPIRED_MESSAGE = "關機被程式阻擋，且沒有在時限內收到確認，已放棄。設備仍在運作，可以重新關機"
NOTHING_TO_CANCEL = "設備目前沒有回應，沒有可取消的關機。"


class PowerUnavailable(Exception):
    """The action cannot be done as the device or server is set up; the message says why."""


@dataclass(frozen=True)
class SshTarget:
    user: str
    host: str


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    message: str


@dataclass(frozen=True)
class AbortResult:
    # AbortOutcome.value, or "offline" when the device did not answer.
    outcome: str
    message: str


@dataclass(frozen=True)
class PowerTarget:
    """What a running sleep or shutdown needs, copied out of the device row."""

    device_id: int
    ssh: SshTarget
    probe_host: str | None
    probe_port: int | None


@dataclass(frozen=True)
class Timings:
    """How long each wait of a shutdown lasts. Replaceable so tests need not wait."""

    abort_window_s: float = ABORT_WINDOW_S
    abort_window_display_s: float = ABORT_WINDOW_DISPLAY_S
    shutdown_timeout_s: float = 60
    confirm_window_s: float = 300
    force_timeout_s: float = 45


@dataclass
class _Signals:
    """What the API tells a running shutdown. Created on the event loop."""

    # The shutdown was cancelled (a cancel that really took effect).
    abort: asyncio.Event = field(default_factory=asyncio.Event)
    # The user confirmed a forced shutdown.
    force: asyncio.Event = field(default_factory=asyncio.Event)


# What each task kind is called, and its audit entry.
_KIND = {
    ACTION_SLEEP: ("睡眠", AUDIT_SLEEP_REQUESTED),
    ACTION_SHUTDOWN: ("關機", AUDIT_SHUTDOWN_REQUESTED),
}


def control_host(device: Device) -> str | None:
    """Where ssh connects: the same address the monitor probes, but it does not
    need a probe port."""
    if device.network_location == "remote":
        return device.tailscale_address or None
    return device.lan_ip or device.tailscale_address or None


def ssh_ready(settings: Settings) -> bool:
    return settings.ssh_key_path is not None and settings.ssh_key_path.is_file()


def power_problem(device: Device, settings: Settings) -> str | None:
    """Why no power action can be sent to this device from here, or None."""
    if device.is_server:
        # Never sleep or shut down the machine DeviceHub itself runs on.
        return "這是 DeviceHub 伺服器本身，不能從這裡執行電源操作"
    if not device.enabled:
        return "這台設備沒有納入監控"
    if device.power_control != POWER_CONTROL_SSH:
        return "這台設備沒有設定 SSH 電源控制通道"
    if not device.ssh_user or not SSH_USER.match(device.ssh_user):
        return "這台設備沒有設定有效的 SSH 使用者"
    if control_host(device) is None:
        return "這台設備沒有區網 IP 或 Tailscale 位址"
    if not ssh_ready(settings):
        return "伺服器尚未設定 SSH 金鑰（DEVICEHUB_SSH_KEY_PATH）"
    return None


def sleep_problem(device: Device, settings: Settings) -> str | None:
    """Why this device cannot be put to sleep or shut down from here: those two
    wait for it to go offline, which needs a probe port."""
    problem = power_problem(device, settings)
    if problem:
        return problem
    if monitor_probe_host(device) is None:
        return "這台設備沒有探測埠，無法確認睡眠或關機是否生效"
    return None


class SshRunner:
    """Runs one whitelisted action on a device. The only place `ssh` is started."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def argv(self, target: SshTarget, action: str) -> list[str]:
        if action not in ACTIONS:
            raise ValueError(f"not a power action: {action!r}")
        if not SSH_USER.match(target.user):
            raise ValueError("not a valid ssh user")
        if not target.host or target.host.startswith("-"):
            raise ValueError("not a valid ssh host")
        settings = self._settings
        if settings.ssh_key_path is None:
            raise ValueError("no ssh key configured")
        args = [
            settings.ssh_path,
            "-o", "BatchMode=yes",  # never ask for a password: fail instead
            "-o", "StrictHostKeyChecking=yes",  # only hosts already in known_hosts
            "-o", "ConnectTimeout=10",
            "-o", "IdentitiesOnly=yes",  # this key, not whatever an agent offers
            "-i", str(settings.ssh_key_path),
        ]  # fmt: skip
        if settings.ssh_known_hosts_path is not None:
            args += ["-o", f"UserKnownHostsFile={settings.ssh_known_hosts_path}"]
        return [*args, f"{target.user}@{target.host}", action]

    async def run(self, target: SshTarget, action: str, timeout: float | None = None) -> SshResult:
        """Run `action` on the device. Never raises for a failed run: the result
        says what happened (timed_out means the outcome is not known)."""
        timeout = self._settings.ssh_timeout_s if timeout is None else timeout
        try:
            argv = self.argv(target, action)
        except ValueError as error:
            log.error("refusing to start ssh: %s", error)
            return SshResult(None, "", "refused")
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            # wait_for only stops waiting; without a kill ssh would hang around.
            await _kill(proc)
            # The command may have reached the device, so this is "not known".
            return SshResult(None, "", "ssh timed out", timed_out=True)
        except OSError as error:
            return SshResult(None, "", str(error))
        out = stdout.decode(errors="replace").strip()
        err = stderr.decode(errors="replace").strip()
        if proc.returncode == 0:
            return SshResult(0, out, err)
        return SshResult(proc.returncode, out, err or f"ssh exited with {proc.returncode}")


async def _kill(proc: "asyncio.subprocess.Process | None") -> None:
    """End the child and collect it, so no zombie is left."""
    if proc is None or proc.returncode is not None:
        return
    try:
        proc.kill()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except (TimeoutError, OSError):
        log.warning("could not reap a timed-out ssh process")


class PowerService(TaskRecorder):
    """Power actions as tracked tasks, run on the server's event loop."""

    kind = "power"

    def __init__(
        self,
        state,
        guard: TaskGuard | None = None,
        probe=tcp_probe,
        runner: SshRunner | None = None,
    ) -> None:
        super().__init__(state, guard)
        # Replaceable so tests neither open connections nor start ssh.
        self.probe = probe
        self.ssh = runner or SshRunner(state.settings)
        settings = state.settings
        self.timings = Timings(
            shutdown_timeout_s=settings.shutdown_timeout_s,
            confirm_window_s=settings.confirm_window_s,
            force_timeout_s=settings.force_timeout_s,
        )
        self._running: set[asyncio.Task] = set()
        # Signals of the shutdowns that are running, by task id.
        self._signals: dict[int, _Signals] = {}

    # ---------- control-channel check ----------

    async def check(self, device_id: int, requested_by: str) -> CheckResult:
        """Send `ping` and see that powerctl.ps1 answers. Raises LookupError for
        an unknown device and PowerUnavailable when it is not set up for this."""
        name, target = await asyncio.to_thread(self._check_target, device_id)
        result = await self.ssh.run(target, CMD_PING, CHECK_TIMEOUT_S)
        if result.ok and result.out.strip() == "ok":
            outcome = CheckResult(True, "控制通道正常：桌機端的 powerctl 有回應")
        elif result.ok:
            # ssh worked but something other than powerctl answered: the key is
            # not bound to the forced command, which is not safe to leave.
            log.warning("power check for device %s: unexpected answer %r", device_id, result.out)
            outcome = CheckResult(
                False,
                "SSH 連得上，但回應不是 powerctl 的 ok：authorized_keys 的 command 可能沒設好",
            )
        else:
            log.warning("power check for device %s failed: %s", device_id, result.err)
            outcome = CheckResult(False, failure_message("控制通道檢查", result))
        await asyncio.to_thread(self._record_check, requested_by, name, outcome)
        return outcome

    def _check_target(self, device_id: int) -> tuple[str, SshTarget]:
        with self._state.session_factory() as session:
            device = session.get(Device, device_id)
            if device is None:
                raise LookupError(device_id)
            problem = power_problem(device, self._state.settings)
            if problem:
                raise PowerUnavailable(problem)
            return device.name, SshTarget(device.ssh_user, control_host(device))

    def _record_check(self, requested_by: str, name: str, outcome: CheckResult) -> None:
        with self._state.session_factory.begin() as session:
            record(session, requested_by, AUDIT_POWER_CHECK, name, "正常" if outcome.ok else "失敗")

    # ---------- requesting a sleep or a shutdown ----------

    async def request_sleep(
        self, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, bool]:
        """Start putting a device to sleep. Returns (task, created).

        While a sleep of the same device is running, that task is returned and
        nothing new starts. Raises LookupError for an unknown device and
        PowerUnavailable when the device is not set up for it or is busy.
        """
        return await self._request(ACTION_SLEEP, device_id, requested_by, source)

    async def request_shutdown(
        self, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, bool]:
        """Start shutting a device down (graceful: a program may block it).
        Same contract as request_sleep."""
        return await self._request(ACTION_SHUTDOWN, device_id, requested_by, source)

    async def _request(
        self, action: str, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, bool]:
        task, target = await asyncio.to_thread(
            self._create, action, device_id, requested_by, source
        )
        if target is not None:
            self._running_ids.add(task.id)
            signals = self._signals[task.id] = _Signals()
            runner = asyncio.create_task(self._run(task.id, action, target, signals))
            self._running.add(runner)
            runner.add_done_callback(self._running.discard)
        return task, target is not None

    def _budget_s(self, action: str) -> float:
        settings = self._state.settings
        budget = settings.ssh_timeout_s + 2 * settings.probe_timeout_s + DEADLINE_SLACK_S
        if action == ACTION_SLEEP:
            return budget + settings.sleep_timeout_s
        # Until the user has to decide: the countdown's cancel window, then the wait.
        return budget + self.timings.abort_window_s + self.timings.shutdown_timeout_s

    def _create(
        self, action: str, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, PowerTarget | None]:
        label, audit_action = _KIND[action]
        with self._create_lock, self._state.session_factory() as session:
            device = session.get(Device, device_id)
            if device is None:
                raise LookupError(device_id)
            problem = sleep_problem(device, self._state.settings)
            if problem:
                raise PowerUnavailable(problem)
            if self.close_abandoned(session, device_id):
                session.commit()
            active = self.guard.active(session, device_id)
            if active is not None:
                if active.action == action:
                    return active, None
                what = action_label(active.action)
                raise PowerUnavailable(f"這台設備正在執行{what}，等它結束再{label}")

            now = utcnow()
            target = PowerTarget(
                device_id=device_id,
                ssh=SshTarget(device.ssh_user, control_host(device)),
                probe_host=monitor_probe_host(device),
                probe_port=device.probe_port,
            )
            task = Task(
                device_id=device_id,
                action=action,
                params={"ssh_user": target.ssh.user},
                source=source,
                requested_by=requested_by,
                status=TASK_RUNNING,
                requested_at=now,
                started_at=now,
                deadline_at=now + timedelta(seconds=self._budget_s(action)),
            )
            session.add(task)
            session.flush()
            record(
                session, requested_by, audit_action, device.name, f"任務 #{task.id}，來源 {source}"
            )
            session.commit()
            session.refresh(task)
            return task, target

    # ---------- cancelling and forcing a shutdown ----------

    async def abort(self, device_id: int, requested_by: str) -> AbortResult:
        """Cancel a shutdown that is counting down (or blocked). Works whoever
        started the shutdown: it is a command to the device, not to a task.

        Raises LookupError for an unknown device and PowerUnavailable when it is
        not set up for power control.
        """
        name, target = await asyncio.to_thread(self._abort_target, device_id)
        # A device that does not answer has nothing to cancel. Without a probe
        # port there is no way to tell, so the cancel is sent anyway.
        if target.probe_host is not None and not await self._online(target):
            result = AbortResult(OFFLINE, NOTHING_TO_CANCEL)
        else:
            sent = await self.ssh.run(target.ssh, CMD_ABORT)
            outcome = interpret_abort(sent)
            log.info(
                "abort for device %s: %s (answer: %s)", device_id, outcome.value, sent.out or "-"
            )
            if outcome is AbortOutcome.FAILED:
                log.warning("abort for device %s failed: %s", device_id, sent.err)
            result = AbortResult(outcome.value, abort_message(outcome))
            if outcome is AbortOutcome.ABORTED:
                # Only a cancel that really took effect ends the running task: a
                # "nothing pending" one means the countdown is over and the
                # shutdown is under way, which the task must go on waiting for.
                task_id = await asyncio.to_thread(self._running_shutdown_id, device_id)
                signals = self._signals.get(task_id) if task_id is not None else None
                if signals is not None:
                    signals.abort.set()
        await asyncio.to_thread(self._record_abort, requested_by, name, result.outcome)
        return result

    def _abort_target(self, device_id: int) -> tuple[str, PowerTarget]:
        with self._state.session_factory() as session:
            device = session.get(Device, device_id)
            if device is None:
                raise LookupError(device_id)
            problem = power_problem(device, self._state.settings)
            if problem:
                raise PowerUnavailable(problem)
            target = PowerTarget(
                device_id=device_id,
                ssh=SshTarget(device.ssh_user, control_host(device)),
                probe_host=monitor_probe_host(device),
                probe_port=device.probe_port,
            )
            return device.name, target

    def _running_shutdown_id(self, device_id: int) -> int | None:
        """The device's shutdown task that is running or waiting for confirmation."""
        with self._state.session_factory() as session:
            return session.scalar(
                select(Task.id)
                .where(
                    Task.device_id == device_id,
                    Task.action == ACTION_SHUTDOWN,
                    Task.status.in_((TASK_RUNNING, TASK_AWAITING_CONFIRMATION)),
                )
                .order_by(Task.id.desc())
            )

    def _record_abort(self, requested_by: str, name: str, outcome: str) -> None:
        with self._state.session_factory.begin() as session:
            record(session, requested_by, AUDIT_SHUTDOWN_ABORTED, name, outcome)

    async def confirm_force(self, device_id: int, requested_by: str) -> Task:
        """The user confirms: shut the device down by force. Raises LookupError for
        an unknown device and PowerUnavailable when it is not set up or no
        shutdown is waiting for the confirmation (a second click finds none)."""
        task = await asyncio.to_thread(self._accept_force, device_id, requested_by)
        signals = self._signals.get(task.id)
        if signals is None:
            log.warning("forced shutdown accepted for task %s but nothing is running it", task.id)
        else:
            signals.force.set()
        return task

    def _accept_force(self, device_id: int, requested_by: str) -> Task:
        with self._create_lock, self._state.session_factory() as session:
            device = session.get(Device, device_id)
            if device is None:
                raise LookupError(device_id)
            problem = power_problem(device, self._state.settings)
            if problem:
                raise PowerUnavailable(problem)
            task = session.scalar(
                select(Task)
                .where(
                    Task.device_id == device_id,
                    Task.action == ACTION_SHUTDOWN,
                    Task.status == TASK_AWAITING_CONFIRMATION,
                )
                .order_by(Task.id.desc())
            )
            if task is None:
                raise PowerUnavailable("沒有等待確認的關機：可能已經過了確認時間，或已被取消")
            settings = self._state.settings
            now = utcnow()
            # Taken in the same step as the runner's expiry check (_claim_expiry):
            # a confirmation either arrives in time or the shutdown has ended.
            task.status = TASK_RUNNING
            task.deadline_at = now + timedelta(
                seconds=settings.ssh_timeout_s
                + self.timings.force_timeout_s
                + 2 * settings.probe_timeout_s
                + DEADLINE_SLACK_S
            )
            params = {**(task.params or {}), "phase": PHASE_FORCING, "forced": True}
            params.pop("phase_until", None)
            task.params = params
            task.result_message = None
            record(session, requested_by, AUDIT_SHUTDOWN_FORCED, device.name, f"任務 #{task.id}")
            session.commit()
            session.refresh(task)
            return task

    # ---------- running ----------

    async def _run(self, task_id: int, action: str, target: PowerTarget, signals: _Signals) -> None:
        label = _KIND[action][0]
        try:
            try:
                if action == ACTION_SLEEP:
                    outcome = await self._sleep(target)
                else:
                    outcome = await self._shutdown(task_id, target, signals)
            except asyncio.CancelledError:
                # Server is stopping; fail_interrupted() closes the task on the next start.
                raise
            except Exception:
                log.exception("%s task %s crashed", action, task_id)
                outcome = Outcome(
                    TASK_FAILED, f"伺服器執行{label}時發生錯誤", error_code=ERROR_INTERNAL
                )
            try:
                await asyncio.to_thread(self._finish, task_id, outcome)
            except Exception:  # _finish does not raise; nothing may end the runner unlogged
                log.exception("could not record the result of %s task %s", action, task_id)
        finally:
            self._running_ids.discard(task_id)
            self._signals.pop(task_id, None)

    async def _online(self, target: PowerTarget) -> bool:
        if target.probe_host is None:
            return False
        return await self.probe(
            target.probe_host, target.probe_port, self._state.settings.probe_timeout_s
        )

    async def _send(self, target: PowerTarget, command: str, label: str) -> Outcome | None:
        """Send one action. None when it went out; otherwise how the task ends."""
        result = await self.ssh.run(target.ssh, command)
        if result.timed_out:
            log.error(
                "%s for device %s: ssh timed out, outcome not known", command, target.device_id
            )
            return Outcome(
                TASK_TIMEOUT, failure_message(label, result), error_code=ERROR_SSH_TIMEOUT
            )
        if not result.ok:
            log.error("%s for device %s failed: %s", command, target.device_id, result.err)
            return Outcome(TASK_FAILED, failure_message(label, result), error_code=ERROR_SSH_FAILED)
        log.info("%s for device %s sent (answer: %s)", command, target.device_id, result.out or "-")
        return None

    async def _pause(self, seconds: float, event: asyncio.Event | None) -> None:
        """Wait `seconds`, or until `event` is set."""
        if event is None:
            await asyncio.sleep(seconds)
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), seconds)

    async def _wait_any(self, events: list[asyncio.Event], timeout: float) -> None:
        waiters = [asyncio.ensure_future(event.wait()) for event in events]
        try:
            await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()

    async def _wait_offline(
        self, target: PowerTarget, timeout: float, abort: asyncio.Event | None = None
    ) -> str:
        """Until the device is offline (OFFLINE), the shutdown is cancelled
        (ABORTED) or `timeout` passes (TIMEOUT). One failed probe is not offline
        (a lost packet, a busy machine): it takes several in a row."""
        tracker = OfflineTracker()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        interval = self._state.settings.power_probe_interval_s
        while loop.time() < deadline:
            # Cancelled before offline: say cancelled, even if both happened.
            if abort is not None and abort.is_set():
                return ABORTED
            if tracker.observe(await self._online(target)):
                return OFFLINE
            await self._pause(interval, abort)
        return ABORTED if abort is not None and abort.is_set() else TIMEOUT

    # ---------- sleep ----------

    async def _sleep(self, target: PowerTarget) -> Outcome:
        # Already off: say so and send nothing (power_bot does the same).
        if not await self._online(target):
            return Outcome(
                TASK_SUCCEEDED,
                "設備目前沒有回應，不需要睡眠，沒有送出指令",
                REASON_ALREADY_OFFLINE,
            )
        failed = await self._send(target, CMD_SLEEP, "睡眠")
        if failed is not None:
            return failed
        if await self._wait_offline(target, self._state.settings.sleep_timeout_s) == OFFLINE:
            return Outcome(TASK_SUCCEEDED, "設備已進入睡眠", REASON_PROBE_OFFLINE)
        return Outcome(
            TASK_FAILED,
            "指令已送出，但設備仍在回應，可能被程式阻擋",
            error_code=ERROR_BLOCKED_BY_APP,
        )

    # ---------- shutdown ----------

    def _set_phase(self, task_id: int, phase: str, until=None) -> None:
        """Record where the shutdown is. Only for display: a failed write is logged
        and the shutdown goes on."""
        try:
            with self._state.session_factory.begin() as session:
                task = session.get(Task, task_id)
                if task is None:
                    return
                params = {**(task.params or {}), "phase": phase}
                params.pop("phase_until", None)
                if until is not None:
                    params["phase_until"] = until.isoformat()
                task.params = params
        except Exception:
            log.warning("could not record the phase of task %s", task_id, exc_info=True)

    def _enter_confirmation(self, task_id: int) -> None:
        """A program blocked the shutdown: wait for the user (status awaiting_confirmation)."""
        window = self.timings.confirm_window_s
        until = utcnow() + timedelta(seconds=window)
        with self._create_lock, self._state.session_factory.begin() as session:
            task = session.get(Task, task_id)
            if task is None:
                return
            task.status = TASK_AWAITING_CONFIRMATION
            task.deadline_at = until
            task.params = {
                **(task.params or {}),
                "phase": PHASE_BLOCKED,
                "phase_until": until.isoformat(),
            }
            task.result_message = BLOCKED_MESSAGE

    def _forced_confirmed(self, task_id: int) -> bool:
        """Whether the user confirmed the forced shutdown. The confirmation time is
        over (or the signal came): a task still waiting is closed as expired.

        The database decides, under the same lock as _accept_force, so exactly one
        of "confirmed in time" and "expired" happens. Only a task that is running
        again (put there by _accept_force) counts as confirmed: any other state,
        a task that is gone included, never leads to a forced shutdown.
        """
        with self._create_lock, self._state.session_factory.begin() as session:
            task = session.get(Task, task_id)
            if task is None:
                return False
            if task.status == TASK_RUNNING:
                return True
            if task.status == TASK_AWAITING_CONFIRMATION:
                # All of it in this one transaction: between this and the runner's
                # final write the task must not read "failed" with the old
                # "waiting for confirmation" sentence.
                task.status = TASK_FAILED
                task.error_code = ERROR_CONFIRMATION_EXPIRED
                task.result_message = EXPIRED_MESSAGE
                task.completed_at = utcnow()
            return False

    @staticmethod
    def _cancelled() -> Outcome:
        return Outcome(TASK_CANCELLED, "已取消關機", error_code=ERROR_ABORTED)

    async def _shutdown(self, task_id: int, target: PowerTarget, signals: _Signals) -> Outcome:
        timings = self.timings
        # Already off: say so and send nothing.
        if not await self._online(target):
            return Outcome(
                TASK_SUCCEEDED,
                "設備目前沒有回應，不需要關機，沒有送出指令",
                REASON_ALREADY_OFFLINE,
            )
        # The intent is a graceful shutdown that a program with unsaved data can
        # block, so that losing the data is only ever what the user confirmed
        # below. Whether it really can be blocked depends on powerctl.ps1: with
        # `shutdown /s /t 20` Windows implies /f and nothing is ever blocked (plan
        # 14.3, code review P1-7).
        failed = await self._send(target, CMD_SHUTDOWN, "關機")
        if failed is not None:
            return failed

        # Phase 1: the countdown is still running, so a cancel can still work.
        shown_until = utcnow() + timedelta(seconds=timings.abort_window_display_s)
        await asyncio.to_thread(self._set_phase, task_id, PHASE_COUNTDOWN, shown_until)
        result = await self._wait_offline(target, timings.abort_window_s, signals.abort)
        if result == ABORTED:
            return self._cancelled()
        if result == OFFLINE:
            return Outcome(TASK_SUCCEEDED, "設備已關機", REASON_PROBE_OFFLINE)

        # Phase 2: past the cancel window; just wait for the shutdown to finish.
        # The cancel signal is still listened to: with a program blocking it,
        # `shutdown /a` can still work.
        await asyncio.to_thread(self._set_phase, task_id, PHASE_WAITING)
        result = await self._wait_offline(target, timings.shutdown_timeout_s, signals.abort)
        if result == ABORTED:
            return self._cancelled()
        if result == OFFLINE:
            return Outcome(TASK_SUCCEEDED, "設備已關機", REASON_PROBE_OFFLINE)

        # Still up: a program is blocking the shutdown. The user decides.
        log.warning("shutdown of device %s still not done: waiting for the user", target.device_id)
        await asyncio.to_thread(self._enter_confirmation, task_id)
        await self._wait_any([signals.abort, signals.force], timings.confirm_window_s)
        if signals.abort.is_set():
            return self._cancelled()
        if not await asyncio.to_thread(self._forced_confirmed, task_id):
            return Outcome(
                TASK_FAILED,
                EXPIRED_MESSAGE,
                error_code=ERROR_CONFIRMATION_EXPIRED,
            )

        # Confirmed (_accept_force has already put the task back to running).
        failed = await self._send(target, CMD_SHUTDOWN_FORCE, "強制關機")
        if failed is not None:
            return failed
        if await self._wait_offline(target, timings.force_timeout_s) == OFFLINE:
            return Outcome(TASK_SUCCEEDED, "設備已強制關機", REASON_PROBE_OFFLINE)
        return Outcome(
            TASK_FAILED,
            "強制關機已送出，但設備仍在回應，請檢查設備狀態",
            error_code=ERROR_BLOCKED_BY_APP,
        )

    # ---------- lifecycle ----------

    async def shutdown(self) -> None:
        # A result still being retried is given up on: fail_interrupted() closes it.
        self._stopping = True
        for runner in list(self._running):
            runner.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)
