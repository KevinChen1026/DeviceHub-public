"""Power actions over SSH (plan 6.2, 11.3).

DeviceHub runs `ssh` against a device whose authorized_keys line for our key
forces `powerctl.ps1`; that dispatcher reads the action from the command line
and accepts only its own whitelist. Two walls, then: the server sends nothing
but the constants below, and the device refuses anything else.

* The action is one of ACTIONS, never text from a user or from the database.
* `ssh` is started from an argument list (no shell); the user name and host
  come from validated device settings and are checked again before every run.
* What ssh prints on failure (addresses, paths, key fingerprints) goes to the
  server log only, flattened and cut (powerlogic.for_log). Task records and API
  answers carry fixed sentences.

Ported from power_bot: run_ssh(), wait_until_offline(), the sleep flow and the
shutdown flow (countdown, cancel window, the forced shutdown the user has to
confirm).

A shutdown is one task from request to end. Its `phase` says where it is:
countdown (the cancel window is open), waiting (past it, waiting for the device
to go offline), blocked (the countdown is over and the device still runs:
status awaiting_confirmation, the user may force it or give up) and forcing.
powerctl.ps1 shuts down with `shutdown /s /t 20`, which implies /f, so no
program can stop it: "blocked" means someone cancelled it on the device (or
from Discord), or the shutdown is slow.

Cancelling and forcing come from the API. Each running task has a _Run in
memory: the target taken when it started (a cancel or a forced shutdown goes
there, whatever the device's settings say meanwhile), the signals, and the few
facts that decide between a cancel and a forced shutdown. Those facts change
only under TaskGuard.lock, the same lock the database side of both takes.
"""

import asyncio
import contextlib
import logging
from collections.abc import Coroutine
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
    abandon_message,
    abort_message,
    failure_message,
    for_log,
    interpret_abort,
)
from app.core.taskguard import Outcome, TaskGuard, TaskRecorder, action_label
from app.core.timeutil import utcnow
from app.models import (
    ACTION_SHUTDOWN,
    ACTION_SLEEP,
    ACTIVE_TASK_STATUSES,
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
from app.schemas.settings import parse_ip, valid_hostname

log = logging.getLogger(__name__)

# Whitelist of actions: exactly the ones powerctl.ps1 knows (a test reads the
# script's switch labels and compares).
CMD_PING = "ping"
CMD_SLEEP = "sleep"
CMD_SHUTDOWN = "shutdown"
CMD_SHUTDOWN_FORCE = "shutdown-force"
CMD_ABORT = "abort"
ACTIONS = frozenset({CMD_PING, CMD_SLEEP, CMD_SHUTDOWN, CMD_SHUTDOWN_FORCE, CMD_ABORT})

# The countdown powerctl.ps1 gives a shutdown ($ShutdownGraceSeconds). These
# must stay in step with that script (plan 6.2).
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
# How much of what ssh prints is kept (each of stdout and stderr). powerctl.ps1
# answers a word or two; the rest is read and thrown away, so a device that
# floods the channel cannot fill the server's memory.
OUTPUT_MAX_BYTES = 16 * 1024

REASON_ALREADY_OFFLINE = "already_offline"
REASON_PROBE_OFFLINE = "probe_offline"

ERROR_SSH_FAILED = "ssh_failed"
ERROR_SSH_TIMEOUT = "ssh_timeout"
# The device kept answering although the command went out. The name is older
# than the finding that nothing on the desktop can block a shutdown.
ERROR_BLOCKED_BY_APP = "blocked_by_app"
ERROR_ABORTED = "aborted"
ERROR_CONFIRMATION_EXPIRED = "confirmation_expired"
ERROR_INTERNAL = "internal_error"

PHASE_COUNTDOWN = "countdown"
PHASE_WAITING = "waiting"
PHASE_BLOCKED = "blocked"
PHASE_FORCING = "forcing"
# In memory only (_Run.phase): the shutdown command has not gone out yet.
_PHASE_STARTING = "starting"

OFFLINE = "offline"
ABORTED = "aborted"
TIMEOUT = "timeout"
FORCED = "forced"

# What the task says while the device still runs after the countdown and the
# user decides. Neutral: nothing on the desktop can block the shutdown (it
# implies /f), so someone cancelled it there, or it is slow.
BLOCKED_MESSAGE = (
    "倒數結束後設備仍在運作（可能有人在設備上取消了關機，或關機較慢），等待確認是否強制關機"
)
# What the task says once the time to confirm has run out.
EXPIRED_MESSAGE = "倒數結束後設備仍在運作，且沒有在時限內確認強制關機，已放棄這次關機，可以重新關機"
CANCELLED_MESSAGE = "已取消關機"
# A cancel while the user was asked to decide (or before the confirmed forced
# shutdown went out) gives the shutdown up, whatever the device answers.
ABANDONED_MESSAGE = "已放棄關機，沒有送出強制關機"
# A cancel before the shutdown command itself went out.
NOT_SENT_MESSAGE = "已取消關機，沒有送出關機指令"
NOTHING_TO_CANCEL = "設備目前沒有回應，沒有可取消的關機。"
NOTHING_TO_CONFIRM = "沒有等待確認的關機：可能已經過了確認時間，或已被取消"
CANCEL_UNDER_WAY = "這次關機正在取消或已經放棄，不能強制關機"
BAD_ADDRESS = "這台設備儲存的位址格式不正確，請到設定頁重新儲存"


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


@dataclass(eq=False)
class _Run:
    """A sleep or shutdown this process is running.

    `phase`, `cancelled`, `abandoned_in`, `force_sent` and `aborts_in_flight`
    decide between a cancel and a forced shutdown. Where that matters they are
    read and changed under TaskGuard.lock (in worker threads); the events only
    wake the runner, which goes by the flags.
    """

    task_id: int
    device_id: int
    action: str
    name: str
    target: PowerTarget
    # Set once a cancel took effect (or gave the shutdown up).
    abort: asyncio.Event = field(default_factory=asyncio.Event)
    # Set once the user's confirmation of a forced shutdown was accepted.
    force: asyncio.Event = field(default_factory=asyncio.Event)
    # A PHASE_*; None once the task has ended in a step of its own (_settle_offline).
    phase: str | None = _PHASE_STARTING
    cancelled: bool = False
    # Cancelled by giving up (before the shutdown went out, or while the user
    # was asked to decide), not by `shutdown /a` taking effect on the device:
    # the phase it was given up in.
    abandoned_in: str | None = None
    force_sent: bool = False
    aborts_in_flight: int = 0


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


def valid_ssh_host(host: str | None) -> bool:
    """Whether `host` may be handed to ssh: an address (an IPv6 zone ID only an
    interface name or number) or a host name. Rows written before these rules
    existed are checked again here, so nothing like "x@y", a NUL or a line break
    ever reaches ssh or the log."""
    if not host or host.startswith("-"):
        return False
    try:
        parse_ip(host)
    except ValueError:
        return valid_hostname(host)
    return True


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
    host = control_host(device)
    if host is None:
        return "這台設備沒有區網 IP 或 Tailscale 位址"
    if not valid_ssh_host(host):
        return BAD_ADDRESS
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


def _target(device: Device) -> PowerTarget:
    return PowerTarget(
        device_id=device.id,
        ssh=SshTarget(device.ssh_user, control_host(device)),
        probe_host=monitor_probe_host(device),
        probe_port=device.probe_port,
    )


class SshRunner:
    """Runs one whitelisted action on a device. The only place `ssh` is started."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def argv(self, target: SshTarget, action: str) -> list[str]:
        if action not in ACTIONS:
            raise ValueError(f"not a power action: {action!r}")
        if not SSH_USER.match(target.user):
            raise ValueError("not a valid ssh user")
        if not valid_ssh_host(target.host):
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
        says what happened (timed_out means the outcome is not known). When the
        caller is cancelled, ssh is ended before the cancellation goes on."""
        timeout = self._settings.ssh_timeout_s if timeout is None else timeout
        try:
            argv = self.argv(target, action)
        except ValueError as error:
            log.error("refusing to start ssh: %s", for_log(str(error)))
            return SshResult(None, "", "refused")
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as error:
            return SshResult(None, "", str(error))
        try:
            stdout, stderr = await asyncio.wait_for(_collect(proc), timeout=timeout)
        except TimeoutError:
            # wait_for only stops waiting; without a kill ssh would hang around.
            await _kill(proc)
            # The command may have reached the device, so this is "not known".
            return SshResult(None, "", "ssh timed out", timed_out=True)
        except asyncio.CancelledError:
            # The server is stopping: leave no ssh behind it.
            await _kill(proc)
            raise
        except OSError as error:
            await _kill(proc)
            return SshResult(None, "", str(error))
        out = stdout.decode(errors="replace").strip()
        err = stderr.decode(errors="replace").strip()
        if proc.returncode == 0:
            return SshResult(0, out, err)
        return SshResult(proc.returncode, out, err or f"ssh exited with {proc.returncode}")


async def _read_capped(stream: asyncio.StreamReader | None) -> bytes:
    """All of `stream`, of which the first OUTPUT_MAX_BYTES are kept."""
    if stream is None:
        return b""
    kept = bytearray()
    while chunk := await stream.read(4096):
        room = OUTPUT_MAX_BYTES - len(kept)
        if room > 0:
            kept += chunk[:room]
    return bytes(kept)


async def _collect(proc: asyncio.subprocess.Process) -> tuple[bytes, bytes]:
    """What the child printed (capped), once it has exited."""
    out, err = await asyncio.gather(_read_capped(proc.stdout), _read_capped(proc.stderr))
    await proc.wait()
    return out, err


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
        log.warning("could not reap an ssh process that was given up on")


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
        # Runners of the tasks, and the request steps that must not be cut in
        # half (see _detached). Both are cancelled when the server stops.
        self._running: set[asyncio.Task] = set()
        self._steps: set[asyncio.Task] = set()
        # The tasks this process runs, by task id. Changed under the guard's lock.
        self._runs: dict[int, _Run] = {}

    def _detached(self, coro: Coroutine):
        """Run a request's step to its end even if the request is cancelled
        meanwhile (a client gone, a timeout): its database write and what has to
        follow it on the loop (starting the runner, the force signal) belong
        together. Only stopping the service cancels it."""
        step = asyncio.ensure_future(coro)
        self._steps.add(step)
        step.add_done_callback(self._step_done)
        return asyncio.shield(step)

    def _step_done(self, step: asyncio.Task) -> None:
        self._steps.discard(step)
        # When the request is gone nobody else reads its error (a 404 or 409).
        if not step.cancelled():
            step.exception()

    def _runs_now(self) -> list[_Run]:
        # A copy: worker threads add to the dict while the loop removes from it.
        return list(self._runs.values())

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
            log.warning(
                "power check for device %s: unexpected answer %s", device_id, for_log(result.out)
            )
            outcome = CheckResult(
                False,
                "SSH 連得上，但回應不是 powerctl 的 ok：authorized_keys 的 command 可能沒設好",
            )
        else:
            log.warning("power check for device %s failed: %s", device_id, for_log(result.err))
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
        return await self._detached(self._start(ACTION_SLEEP, device_id, requested_by, source))

    async def request_shutdown(
        self, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, bool]:
        """Start shutting a device down (a countdown the user can cancel). Same
        contract as request_sleep."""
        return await self._detached(self._start(ACTION_SHUTDOWN, device_id, requested_by, source))

    async def _start(
        self, action: str, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, bool]:
        task, run = await asyncio.to_thread(self._create, action, device_id, requested_by, source)
        if run is not None:
            runner = asyncio.create_task(self._run(run))
            self._running.add(runner)
            runner.add_done_callback(self._running.discard)
        return task, run is not None

    def _wait_s(self, seconds: float) -> float:
        """How long a wait for the device to go offline may really take: one
        more probe and pause can start just before its end."""
        settings = self._state.settings
        return seconds + settings.probe_timeout_s + settings.power_probe_interval_s

    def _slack_s(self) -> float:
        # Beyond the steps themselves: database steps that wait out a locked database.
        return DEADLINE_SLACK_S + 2 * sum(self.finish_retry_delays)

    def _budget_s(self, action: str) -> float:
        settings = self._state.settings
        # The first probe, then the command.
        budget = settings.probe_timeout_s + settings.ssh_timeout_s + self._slack_s()
        if action == ACTION_SLEEP:
            return budget + self._wait_s(settings.sleep_timeout_s)
        # Until the user has to decide: the countdown's cancel window, then the wait.
        timings = self.timings
        return (
            budget + self._wait_s(timings.abort_window_s) + self._wait_s(timings.shutdown_timeout_s)
        )

    def _force_budget_s(self) -> float:
        settings = self._state.settings
        return settings.ssh_timeout_s + self._wait_s(self.timings.force_timeout_s) + self._slack_s()

    def _create(
        self, action: str, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, _Run | None]:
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
            # Taken now and kept: what the settings say later does not matter
            # to this task (the settings page refuses changing them meanwhile).
            target = _target(device)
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
            run = _Run(task.id, device_id, action, device.name, target)
            # Under the lock that close_abandoned() runs under: from here no
            # other request takes the task for abandoned.
            self._runs[task.id] = run
            self._running_ids.add(task.id)
            return task, run

    # ---------- cancelling and forcing a shutdown ----------

    async def abort(self, device_id: int, requested_by: str) -> AbortResult:
        """Cancel a shutdown. Works whoever started it: it is a command to the
        device, not to a task.

        During the countdown (and while waiting for the device to go offline)
        only a cancel the device confirms ends the task. Before the shutdown
        command went out, once the user is asked to decide, and after a
        confirmed forced shutdown but before it went out, a cancel gives the
        shutdown up: the task ends as cancelled whatever the device answers,
        and `shutdown /a` is still sent in case something is pending there.

        Raises LookupError for an unknown device and PowerUnavailable when it is
        not set up for power control (both only without a task of ours: one
        that runs uses the target it started with).
        """
        return await self._detached(self._abort(device_id, requested_by))

    async def _abort(self, device_id: int, requested_by: str) -> AbortResult:
        run, name, target, abandon = await asyncio.to_thread(self._begin_abort, device_id)
        if abandon:
            run.abort.set()
        took_effect = False
        try:
            # A device that does not answer has nothing to cancel. Without a probe
            # port there is no way to tell, so the cancel is sent anyway.
            if target.probe_host is not None and not await self._online(target):
                outcome = OFFLINE
            else:
                sent = await self.ssh.run(target.ssh, CMD_ABORT)
                answer = interpret_abort(sent)
                outcome = answer.value
                log.info(
                    "abort for device %s: %s (answer: %s)",
                    device_id,
                    outcome,
                    for_log(sent.out) or "-",
                )
                if answer is AbortOutcome.FAILED:
                    log.warning("abort for device %s failed: %s", device_id, for_log(sent.err))
                took_effect = answer is AbortOutcome.ABORTED
        finally:
            if run is not None and await asyncio.to_thread(self._end_abort, run, took_effect):
                run.abort.set()
        if abandon:
            result = AbortResult(outcome, abandon_message(outcome))
            detail = f"{outcome}，放棄任務 #{run.task_id}"
        else:
            message = (
                NOTHING_TO_CANCEL if outcome == OFFLINE else abort_message(AbortOutcome(outcome))
            )
            result = AbortResult(outcome, message)
            detail = outcome
        await asyncio.to_thread(self._record_abort, requested_by, device_id, name, detail)
        return result

    def _begin_abort(self, device_id: int) -> tuple[_Run | None, str, PowerTarget, bool]:
        """(run, device name, target, whether this cancel gives the shutdown up).

        With a shutdown of ours running, its own target is used, and the cancel
        is counted as in flight until it is answered (see _accept_force)."""
        with self._create_lock:
            for run in self._runs_now():
                if run.device_id == device_id and run.action == ACTION_SHUTDOWN:
                    run.aborts_in_flight += 1
                    if not run.cancelled and (
                        run.phase in (_PHASE_STARTING, PHASE_BLOCKED)
                        or (run.phase == PHASE_FORCING and not run.force_sent)
                    ):
                        run.cancelled = True
                        run.abandoned_in = run.phase
                    return run, run.name, run.target, run.abandoned_in is not None
            with self._state.session_factory() as session:
                device = session.get(Device, device_id)
                if device is None:
                    raise LookupError(device_id)
                problem = power_problem(device, self._state.settings)
                if problem:
                    raise PowerUnavailable(problem)
                return None, device.name, _target(device), False

    def _end_abort(self, run: _Run, took_effect: bool) -> bool:
        """The device has answered a cancel (or it was not sent). Whether the
        runner is to be woken: only a cancel that really took effect ends a task
        that is not given up, as "nothing pending" means the countdown is over
        and the shutdown is under way, which the task must go on waiting for.

        Under the lock, like the count's increase in _begin_abort: a lost
        update would let a forced shutdown through while a cancel is answered,
        or refuse one for good."""
        with self._create_lock:
            run.aborts_in_flight -= 1
            if took_effect and not run.cancelled:
                run.cancelled = True
                return True
            return False

    def _record_abort(self, requested_by: str, device_id: int, name: str, detail: str) -> None:
        with self._state.session_factory.begin() as session:
            # Its name now: it may have been renamed since the task began.
            current = session.scalar(select(Device.name).where(Device.id == device_id))
            record(session, requested_by, AUDIT_SHUTDOWN_ABORTED, current or name, detail)

    async def confirm_force(self, device_id: int, requested_by: str) -> Task:
        """The user confirms: shut the device down by force. Raises LookupError for
        an unknown device and PowerUnavailable when it is not set up, or no
        shutdown of ours is waiting for the confirmation (a second click finds
        none), or a cancel of it is under way."""
        return await self._detached(self._force(device_id, requested_by))

    async def _force(self, device_id: int, requested_by: str) -> Task:
        task, run = await asyncio.to_thread(self._accept_force, device_id, requested_by)
        run.force.set()
        return task

    def _accept_force(self, device_id: int, requested_by: str) -> tuple[Task, _Run]:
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
                raise PowerUnavailable(NOTHING_TO_CONFIRM)
            run = self._runs.get(task.id)
            if run is None or task.id not in self._running_ids:
                # Nothing would ever send it: the runner is gone (its result
                # could not be written) and the task waits to be closed.
                log.warning("refusing to force task %s: nothing is running it", task.id)
                raise PowerUnavailable(NOTHING_TO_CONFIRM)
            if run.cancelled or run.aborts_in_flight:
                raise PowerUnavailable(CANCEL_UNDER_WAY)
            now = utcnow()
            if task.deadline_at is None or task.deadline_at <= now:
                # The runner is about to close it as expired.
                raise PowerUnavailable(NOTHING_TO_CONFIRM)
            # Taken in the same step as the runner's expiry check (_forced_confirmed):
            # a confirmation either arrives in time or the shutdown has ended.
            task.status = TASK_RUNNING
            task.deadline_at = now + timedelta(seconds=self._force_budget_s())
            params = {**(task.params or {}), "phase": PHASE_FORCING, "forced": True}
            params.pop("phase_until", None)
            task.params = params
            task.result_message = None
            record(session, requested_by, AUDIT_SHUTDOWN_FORCED, device.name, f"任務 #{task.id}")
            session.commit()
            run.phase = PHASE_FORCING
            session.refresh(task)
            return task, run

    # ---------- running ----------

    async def _run(self, run: _Run) -> None:
        label = _KIND[run.action][0]
        try:
            try:
                if run.action == ACTION_SLEEP:
                    outcome = await self._sleep(run.target)
                else:
                    outcome = await self._shutdown(run)
            except asyncio.CancelledError:
                # Server is stopping; fail_interrupted() closes the task on the next start.
                raise
            except Exception:
                log.exception("%s task %s crashed", run.action, run.task_id)
                outcome = Outcome(
                    TASK_FAILED, f"伺服器執行{label}時發生錯誤", error_code=ERROR_INTERNAL
                )
            try:
                await asyncio.to_thread(self._finish, run.task_id, outcome)
            except Exception:  # _finish does not raise; nothing may end the runner unlogged
                log.exception("could not record the result of %s task %s", run.action, run.task_id)
        finally:
            self._running_ids.discard(run.task_id)
            self._runs.pop(run.task_id, None)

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
            log.error("%s for device %s failed: %s", command, target.device_id, for_log(result.err))
            return Outcome(TASK_FAILED, failure_message(label, result), error_code=ERROR_SSH_FAILED)
        log.info(
            "%s for device %s sent (answer: %s)",
            command,
            target.device_id,
            for_log(result.out) or "-",
        )
        return None

    async def _pause(self, seconds: float, event: asyncio.Event | None) -> None:
        """Wait `seconds`, or until `event` is set."""
        if event is None:
            await asyncio.sleep(seconds)
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), seconds)

    async def _wait_any(self, events: list[asyncio.Event], timeout: float) -> None:
        """Until one of `events` is set or `timeout` passes."""
        waiters = [asyncio.ensure_future(event.wait()) for event in events]
        try:
            await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            # Let them finish being cancelled, so none is left pending.
            await asyncio.gather(*waiters, return_exceptions=True)

    async def _wait_offline(
        self, target: PowerTarget, timeout: float, run: _Run | None = None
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
            if run is not None and run.cancelled:
                return ABORTED
            if tracker.observe(await self._online(target)):
                return OFFLINE
            await self._pause(interval, run.abort if run is not None else None)
        return ABORTED if run is not None and run.cancelled else TIMEOUT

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
                if task is None or task.status not in ACTIVE_TASK_STATUSES:
                    return
                params = {**(task.params or {}), "phase": phase}
                params.pop("phase_until", None)
                if until is not None:
                    params["phase_until"] = until.isoformat()
                task.params = params
        except Exception:
            log.warning("could not record the phase of task %s", task_id, exc_info=True)

    def _enter_confirmation(self, run: _Run) -> bool:
        """The countdown is over and the device still runs: wait for the user
        (status awaiting_confirmation). False when the task is no longer ours
        to change: cancelled meanwhile, or closed from outside."""
        window = self.timings.confirm_window_s
        until = utcnow() + timedelta(seconds=window)
        with self._create_lock, self._state.session_factory.begin() as session:
            if run.cancelled:
                return False
            task = session.get(Task, run.task_id)
            if task is None or task.status != TASK_RUNNING:
                return False
            task.status = TASK_AWAITING_CONFIRMATION
            task.deadline_at = until
            task.params = {
                **(task.params or {}),
                "phase": PHASE_BLOCKED,
                "phase_until": until.isoformat(),
            }
            task.result_message = BLOCKED_MESSAGE
            # Set before the commit: should it fail, a cancel meanwhile has given
            # up a task that is still running, which the runner then ends.
            run.phase = PHASE_BLOCKED
        return True

    def _forced_confirmed(self, task_id: int, run: _Run | None = None) -> bool:
        """Whether the user confirmed the forced shutdown. The confirmation time is
        over (or the signal came): a task still waiting is closed as expired.

        The database decides, under the same lock as _accept_force, so exactly one
        of "confirmed in time" and "expired" happens. Only a task that is running
        again (put there by _accept_force) counts as confirmed: any other state,
        a task that is gone included, never leads to a forced shutdown. A task
        given up meanwhile is left for the runner to close as cancelled.
        """
        with self._create_lock, self._state.session_factory.begin() as session:
            if run is not None and run.cancelled:
                return False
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

    def _claim_send(self, run: _Run) -> bool:
        """Whether the shutdown command may go out now. From here a cancel is
        sent to the device as a real cancel; before it, a cancel gives the
        shutdown up (nothing to cancel there yet)."""
        with self._create_lock:
            if run.cancelled:
                return False
            run.phase = PHASE_COUNTDOWN
            return True

    def _claim_force_send(self, run: _Run) -> bool:
        """Whether the forced shutdown may go out now. From here a cancel is sent
        to the device as a real cancel; before it, a cancel gives the shutdown up."""
        with self._create_lock:
            if run.cancelled:
                return False
            run.force_sent = True
            return True

    def _settle_offline(self, run: _Run) -> Outcome:
        """The device went offline while the user was asked to decide: the
        shutdown went through after all. Decided under the lock, so a forced
        shutdown is not accepted for a device that is already off."""
        with self._create_lock, self._state.session_factory.begin() as session:
            if run.cancelled:
                return self._cancelled(run)
            outcome = Outcome(TASK_SUCCEEDED, "設備已關機", REASON_PROBE_OFFLINE)
            task = session.get(Task, run.task_id)
            if task is not None and task.status in ACTIVE_TASK_STATUSES:
                task.status = outcome.status
                task.success_reason = outcome.success_reason
                task.error_code = None
                task.result_message = outcome.message
                task.completed_at = utcnow()
            # A cancel from now on is an ordinary one, not giving anything up.
            run.phase = None
            return outcome

    async def _await_decision(self, run: _Run, window: float) -> str:
        """While the user decides: ABORTED (given up), FORCED (confirmed), OFFLINE
        (the device went off after all) or TIMEOUT. The device is still probed,
        so one that shuts down late is not shown as waiting for the user."""
        tracker = OfflineTracker()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + window
        interval = self._state.settings.power_probe_interval_s
        while True:
            if run.cancelled:
                return ABORTED
            if run.force.is_set():
                return FORCED
            remaining = deadline - loop.time()
            if remaining <= 0:
                return TIMEOUT
            if tracker.observe(await self._online(run.target)):
                return OFFLINE
            await self._wait_any([run.abort, run.force], min(interval, remaining))

    @staticmethod
    def _cancelled(run: _Run) -> Outcome:
        if run.abandoned_in is None:
            message = CANCELLED_MESSAGE
        elif run.abandoned_in == _PHASE_STARTING:
            message = NOT_SENT_MESSAGE
        else:
            message = ABANDONED_MESSAGE
        return Outcome(TASK_CANCELLED, message, error_code=ERROR_ABORTED)

    async def _shutdown(self, run: _Run) -> Outcome:
        timings = self.timings
        target = run.target
        # Already off: say so and send nothing.
        if not await self._online(target):
            return Outcome(
                TASK_SUCCEEDED,
                "設備目前沒有回應，不需要關機，沒有送出指令",
                REASON_ALREADY_OFFLINE,
            )
        # A cancel that came before the command goes out (the user changed their
        # mind at once) gives the shutdown up: the device has nothing to cancel yet.
        if not await asyncio.to_thread(self._claim_send, run):
            return self._cancelled(run)
        # powerctl.ps1 runs `shutdown /s /t 20`: a countdown, after which Windows
        # closes every program (/t implies /f). Cancelling in the countdown is the
        # only protection for unsaved data (decided 2026-12-01, plan 14.3).
        failed = await self._send(target, CMD_SHUTDOWN, "關機")
        if failed is not None:
            return failed

        # Phase 1: the countdown is still running, so a cancel can still work.
        shown_until = utcnow() + timedelta(seconds=timings.abort_window_display_s)
        await asyncio.to_thread(self._set_phase, run.task_id, PHASE_COUNTDOWN, shown_until)
        result = await self._wait_offline(target, timings.abort_window_s, run)
        if result == ABORTED:
            return self._cancelled(run)
        if result == OFFLINE:
            return Outcome(TASK_SUCCEEDED, "設備已關機", REASON_PROBE_OFFLINE)

        # Phase 2: past the cancel window; just wait for the shutdown to finish.
        # A cancel that still reaches a pending shutdown ends the task too.
        run.phase = PHASE_WAITING
        await asyncio.to_thread(self._set_phase, run.task_id, PHASE_WAITING)
        result = await self._wait_offline(target, timings.shutdown_timeout_s, run)
        if result == ABORTED:
            return self._cancelled(run)
        if result == OFFLINE:
            return Outcome(TASK_SUCCEEDED, "設備已關機", REASON_PROBE_OFFLINE)

        # Still up after the countdown: someone cancelled it on the device, or it
        # is slow. The user decides: force it, or give up.
        log.warning("shutdown of device %s still not done: waiting for the user", target.device_id)
        if not await asyncio.to_thread(self._retrying, self._enter_confirmation, run):
            if run.cancelled:
                return self._cancelled(run)
            # Closed from outside; _finish leaves the first ending standing.
            return Outcome(TASK_FAILED, "關機任務已在別處結束", error_code=ERROR_INTERNAL)
        decision = await self._await_decision(run, timings.confirm_window_s)
        if decision == ABORTED:
            return self._cancelled(run)
        if decision == OFFLINE:
            return await asyncio.to_thread(self._retrying, self._settle_offline, run)
        if not await asyncio.to_thread(self._retrying, self._forced_confirmed, run.task_id, run):
            if run.cancelled:
                return self._cancelled(run)
            return Outcome(TASK_FAILED, EXPIRED_MESSAGE, error_code=ERROR_CONFIRMATION_EXPIRED)

        # Confirmed (_accept_force has already put the task back to running). A
        # cancel that came after the confirmation still wins until it goes out.
        if not await asyncio.to_thread(self._claim_force_send, run):
            return self._cancelled(run)
        failed = await self._send(target, CMD_SHUTDOWN_FORCE, "強制關機")
        if failed is not None:
            return failed
        # `shutdown /s /f /t 3` can still be cancelled in its 3 seconds.
        result = await self._wait_offline(target, timings.force_timeout_s, run)
        if result == ABORTED:
            return self._cancelled(run)
        if result == OFFLINE:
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
        pending = [*self._steps, *self._running]
        for step in pending:
            step.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
