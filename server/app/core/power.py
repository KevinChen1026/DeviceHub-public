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

Ported from power_bot: run_ssh(), wait_until_offline() and the sleep flow.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta

from app.config import Settings
from app.core.audit import AUDIT_POWER_CHECK, AUDIT_SLEEP_REQUESTED, record
from app.core.monitor import probe_host as monitor_probe_host
from app.core.monitor import tcp_probe
from app.core.powerlogic import OfflineTracker, SshResult, failure_message
from app.core.taskguard import Outcome, TaskGuard, TaskRecorder, action_label
from app.core.timeutil import utcnow
from app.models import (
    ACTION_SLEEP,
    POWER_CONTROL_SSH,
    SSH_USER,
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

# The control-channel check answers within a few seconds or not at all.
CHECK_TIMEOUT_S = 15.0
# Extra time a task is given beyond its own steps before it counts as abandoned.
DEADLINE_SLACK_S = 10.0

REASON_ALREADY_OFFLINE = "already_offline"
REASON_PROBE_OFFLINE = "probe_offline"

ERROR_SSH_FAILED = "ssh_failed"
ERROR_SSH_TIMEOUT = "ssh_timeout"
ERROR_BLOCKED_BY_APP = "blocked_by_app"
ERROR_INTERNAL = "internal_error"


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
class SleepTarget:
    """What a running sleep needs, copied out of the device row."""

    device_id: int
    ssh: SshTarget
    probe_host: str | None
    probe_port: int | None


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
    problem = power_problem(device, settings)
    if problem:
        return problem
    if monitor_probe_host(device) is None:
        return "這台設備沒有探測埠，無法確認睡眠是否生效"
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
        self._running: set[asyncio.Task] = set()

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

    # ---------- sleep ----------

    async def request_sleep(
        self, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, bool]:
        """Start putting a device to sleep. Returns (task, created).

        While a sleep of the same device is running, that task is returned and
        nothing new starts. Raises LookupError for an unknown device and
        PowerUnavailable when the device is not set up for it or is busy.
        """
        task, target = await asyncio.to_thread(self._create_sleep, device_id, requested_by, source)
        if target is not None:
            self._running_ids.add(task.id)
            runner = asyncio.create_task(self._run(task.id, target))
            self._running.add(runner)
            runner.add_done_callback(self._running.discard)
        return task, target is not None

    def _create_sleep(
        self, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, SleepTarget | None]:
        settings = self._state.settings
        with self._create_lock, self._state.session_factory() as session:
            device = session.get(Device, device_id)
            if device is None:
                raise LookupError(device_id)
            problem = sleep_problem(device, settings)
            if problem:
                raise PowerUnavailable(problem)
            if self.close_abandoned(session, device_id):
                session.commit()
            active = self.guard.active(session, device_id)
            if active is not None:
                if active.action == ACTION_SLEEP:
                    return active, None
                what = action_label(active.action)
                raise PowerUnavailable(f"這台設備正在執行{what}，等它結束再睡眠")

            now = utcnow()
            target = SleepTarget(
                device_id=device_id,
                ssh=SshTarget(device.ssh_user, control_host(device)),
                probe_host=monitor_probe_host(device),
                probe_port=device.probe_port,
            )
            budget = settings.ssh_timeout_s + settings.sleep_timeout_s
            budget += 2 * settings.probe_timeout_s + DEADLINE_SLACK_S
            task = Task(
                device_id=device_id,
                action=ACTION_SLEEP,
                params={"ssh_user": target.ssh.user},
                source=source,
                requested_by=requested_by,
                status=TASK_RUNNING,
                requested_at=now,
                started_at=now,
                deadline_at=now + timedelta(seconds=budget),
            )
            session.add(task)
            session.flush()
            record(
                session,
                requested_by,
                AUDIT_SLEEP_REQUESTED,
                device.name,
                f"任務 #{task.id}，來源 {source}",
            )
            session.commit()
            session.refresh(task)
            return task, target

    # ---------- running ----------

    async def _run(self, task_id: int, target: SleepTarget) -> None:
        try:
            try:
                outcome = await self._sleep(target)
            except asyncio.CancelledError:
                # Server is stopping; fail_interrupted() closes the task on the next start.
                raise
            except Exception:
                log.exception("sleep task %s crashed", task_id)
                outcome = Outcome(
                    TASK_FAILED, "伺服器執行睡眠時發生錯誤", error_code=ERROR_INTERNAL
                )
            try:
                await asyncio.to_thread(self._finish, task_id, outcome)
            except Exception:  # _finish does not raise; nothing may end the runner unlogged
                log.exception("could not record the result of sleep task %s", task_id)
        finally:
            self._running_ids.discard(task_id)

    async def _online(self, target: SleepTarget) -> bool:
        if target.probe_host is None:
            return False
        return await self.probe(
            target.probe_host, target.probe_port, self._state.settings.probe_timeout_s
        )

    async def _sleep(self, target: SleepTarget) -> Outcome:
        settings = self._state.settings
        # Already off: say so and send nothing (power_bot does the same).
        if not await self._online(target):
            return Outcome(
                TASK_SUCCEEDED,
                "設備目前沒有回應，不需要睡眠，沒有送出指令",
                REASON_ALREADY_OFFLINE,
            )

        result = await self.ssh.run(target.ssh, CMD_SLEEP)
        if result.timed_out:
            log.error("sleep for device %s: ssh timed out, outcome not known", target.device_id)
            return Outcome(
                TASK_TIMEOUT, failure_message("睡眠", result), error_code=ERROR_SSH_TIMEOUT
            )
        if not result.ok:
            log.error("sleep for device %s failed: %s", target.device_id, result.err)
            return Outcome(
                TASK_FAILED, failure_message("睡眠", result), error_code=ERROR_SSH_FAILED
            )
        log.info("sleep for device %s sent (answer: %s)", target.device_id, result.out or "-")

        # One failed probe is not "offline" (a lost packet, a busy machine).
        tracker = OfflineTracker()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + settings.sleep_timeout_s
        while loop.time() < deadline:
            if tracker.observe(await self._online(target)):
                return Outcome(TASK_SUCCEEDED, "設備已進入睡眠", REASON_PROBE_OFFLINE)
            await asyncio.sleep(settings.power_probe_interval_s)
        return Outcome(
            TASK_FAILED,
            "指令已送出，但設備仍在回應，可能被程式阻擋",
            error_code=ERROR_BLOCKED_BY_APP,
        )

    # ---------- lifecycle ----------

    async def shutdown(self) -> None:
        # A result still being retried is given up on: fail_interrupted() closes it.
        self._stopping = True
        for runner in list(self._running):
            runner.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)
