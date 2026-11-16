"""Wake-on-LAN as a tracked task (plan 6.1).

Sending the magic packet proves nothing: the task succeeds only once the device
answers on its probe port or its agent reports, and times out otherwise. The
packet and the waiting are ported from power_bot (`send_magic_packet`,
`wait_until_online`).
"""

import asyncio
import logging
import socket
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.core.audit import AUDIT_WAKE_REQUESTED, record
from app.core.monitor import expects_agent, tcp_probe
from app.core.monitor import probe_host as monitor_probe_host
from app.core.timeutil import utcnow
from app.models import (
    ACTION_WOL,
    ACTIVE_TASK_STATUSES,
    LOCATION_HOME,
    TASK_FAILED,
    TASK_RUNNING,
    TASK_SUCCEEDED,
    TASK_TIMEOUT,
    Device,
    Task,
)

log = logging.getLogger(__name__)

WOL_PORT = 9
# Sent a few times in a row: a single UDP broadcast can get lost (plan 6.1).
PACKET_COUNT = 3
PACKET_GAP_S = 0.3
# Pauses between attempts to record a task's result (e.g. while the database is
# locked). After the last one the task is left running in the database, and is
# closed by close_abandoned() once its deadline has passed.
FINISH_RETRY_DELAYS_S = (0.5, 1.0, 2.0, 5.0)

REASON_ALREADY_ONLINE = "already_online"
REASON_PROBE_PORT = "probe_port"
REASON_AGENT_HEARTBEAT = "agent_heartbeat"

ERROR_TIMEOUT = "timeout"
ERROR_SEND_FAILED = "send_failed"
ERROR_INTERRUPTED = "interrupted"
ERROR_INTERNAL = "internal_error"

Probe = Callable[[str, int, float], Awaitable[bool]]
Send = Callable[[str, str], None]


class WakeUnavailable(Exception):
    """The device cannot be woken as it is configured; the message says why."""


def send_magic_packet(mac: str, broadcast: str) -> None:
    raw = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(raw) != 6:
        raise ValueError(f"not a MAC address: {mac!r}")
    packet = b"\xff" * 6 + raw * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, (broadcast, WOL_PORT))


def wake_problem(device: Device) -> str | None:
    """Why this device cannot be woken from here, or None when it can."""
    if not device.enabled:
        return "這台設備沒有納入監控"
    if device.network_location != LOCATION_HOME:
        return "外地設備無法用 Wake-on-LAN 喚醒"
    if not device.wol_enabled:
        return "這台設備沒有啟用 Wake-on-LAN"
    if not device.mac_address:
        return "這台設備沒有設定 MAC 位址"
    if monitor_probe_host(device) is None and not expects_agent(device):
        return "這台設備沒有探測埠也沒有 Agent，無法確認是否上線"
    return None


@dataclass(frozen=True)
class WakeTarget:
    """What a running wake needs to know, copied out of the device row."""

    device_id: int
    mac: str
    broadcast: str
    probe_host: str | None
    probe_port: int | None
    started_at: datetime


@dataclass(frozen=True)
class Outcome:
    status: str
    message: str
    success_reason: str | None = None
    error_code: str | None = None


class WakeService:
    """Creates wake tasks and runs them on the server's event loop."""

    def __init__(self, state, probe: Probe = tcp_probe, send: Send = send_magic_packet) -> None:
        self._state = state
        # Replaceable so tests neither send packets nor open connections.
        self.probe = probe
        self.send = send
        self.packet_gap_s = PACKET_GAP_S
        self.finish_retry_delays: tuple[float, ...] = FINISH_RETRY_DELAYS_S
        # Makes "look for an unfinished task, else create one" a single step.
        self._create_lock = threading.Lock()
        self._running: set[asyncio.Task] = set()
        # Tasks a runner of this process is still working on (until its result
        # is recorded or given up on). Read from worker threads.
        self._running_ids: set[int] = set()
        self._stopping = False

    # ---------- requesting ----------

    async def request(self, device_id: int, requested_by: str, source: str) -> tuple[Task, bool]:
        """Start waking a device. Returns (task, created).

        While a wake of the same device is still running, that task is returned
        and nothing new starts. Raises LookupError for an unknown device and
        WakeUnavailable when the device is not set up for it.
        """
        task, target = await asyncio.to_thread(self._create, device_id, requested_by, source)
        if target is not None:
            self._running_ids.add(task.id)
            runner = asyncio.create_task(self._run(task.id, target))
            self._running.add(runner)
            runner.add_done_callback(self._running.discard)
        return task, target is not None

    def _create(
        self, device_id: int, requested_by: str, source: str
    ) -> tuple[Task, WakeTarget | None]:
        settings = self._state.settings
        with self._create_lock, self._state.session_factory() as session:
            device = session.get(Device, device_id)
            if device is None:
                raise LookupError(device_id)
            problem = wake_problem(device)
            if problem:
                raise WakeUnavailable(problem)
            if self.close_abandoned(session, device_id):
                session.commit()
            active = session.scalar(
                select(Task)
                .where(
                    Task.device_id == device_id,
                    Task.action == ACTION_WOL,
                    Task.status.in_(ACTIVE_TASK_STATUSES),
                )
                .order_by(Task.id.desc())
            )
            if active is not None:
                return active, None

            now = utcnow()
            target = WakeTarget(
                device_id=device_id,
                mac=device.mac_address,
                broadcast=device.wol_broadcast or settings.wol_broadcast,
                probe_host=monitor_probe_host(device),
                probe_port=device.probe_port,
                started_at=now,
            )
            task = Task(
                device_id=device_id,
                action=ACTION_WOL,
                params={"mac": target.mac, "broadcast": target.broadcast},
                source=source,
                requested_by=requested_by,
                status=TASK_RUNNING,
                requested_at=now,
                started_at=now,
                deadline_at=now + timedelta(seconds=settings.wol_timeout_s),
            )
            session.add(task)
            session.flush()
            # Same transaction as the task. Only a wake that starts is recorded:
            # a request answered with the one already running changes nothing.
            record(
                session,
                requested_by,
                AUDIT_WAKE_REQUESTED,
                device.name,
                f"任務 #{task.id}，來源 {source}",
            )
            session.commit()
            session.refresh(task)
            return task, target

    # ---------- running ----------

    async def _run(self, task_id: int, target: WakeTarget) -> None:
        try:
            try:
                outcome = await self._wake(target)
            except asyncio.CancelledError:
                # Server is stopping; fail_interrupted() closes the task on the next start.
                raise
            except Exception:
                log.exception("wake task %s crashed", task_id)
                outcome = Outcome(
                    TASK_FAILED, "伺服器執行喚醒時發生錯誤", error_code=ERROR_INTERNAL
                )
            try:
                await asyncio.to_thread(self._finish, task_id, outcome)
            except Exception:  # _finish does not raise; nothing may end the runner unlogged
                log.exception("could not record the result of wake task %s", task_id)
        finally:
            # From here on close_abandoned() may close the task if it is still open.
            self._running_ids.discard(task_id)

    async def _probe_ok(self, target: WakeTarget) -> bool:
        if target.probe_host is None:
            return False
        timeout = self._state.settings.probe_timeout_s
        return await self.probe(target.probe_host, target.probe_port, timeout)

    async def _wake(self, target: WakeTarget) -> Outcome:
        settings = self._state.settings

        # Already on: say so and send nothing. The probe is made now rather than
        # read from the monitor, whose verdict can be most of a minute old.
        # Without a probe port there is no such check: the agent's last
        # heartbeat can be up to a timeout old, and the device may have shut
        # down since. A packet to a running machine does no harm; a missing one
        # to a machine that is off is the failure to avoid.
        if target.probe_host is not None and await self._probe_ok(target):
            return Outcome(TASK_SUCCEEDED, "設備已經在線，沒有送出喚醒封包", REASON_ALREADY_ONLINE)

        try:
            for sent in range(PACKET_COUNT):
                if sent:
                    await asyncio.sleep(self.packet_gap_s)
                self.send(target.mac, target.broadcast)
        except (OSError, ValueError) as error:
            log.warning("could not send magic packet for device %s: %s", target.device_id, error)
            return Outcome(
                TASK_FAILED, f"喚醒封包送不出去（{error}）", error_code=ERROR_SEND_FAILED
            )

        loop = asyncio.get_running_loop()
        deadline = loop.time() + settings.wol_timeout_s
        while loop.time() < deadline:
            await asyncio.sleep(settings.wol_probe_interval_s)
            if await self._probe_ok(target):
                return Outcome(
                    TASK_SUCCEEDED, f"已上線：探測埠 {target.probe_port} 可連線", REASON_PROBE_PORT
                )
            live = self._state.store.get(target.device_id)
            if live and live.last_seen_at and live.last_seen_at > target.started_at:
                return Outcome(TASK_SUCCEEDED, "已上線：Agent 回報心跳", REASON_AGENT_HEARTBEAT)
        return Outcome(
            TASK_TIMEOUT,
            f"封包已送出，但 {settings.wol_timeout_s:g} 秒內沒有上線",
            error_code=ERROR_TIMEOUT,
        )

    def _finish(self, task_id: int, outcome: Outcome) -> bool:
        """Record the outcome, retrying a few times. Never raises.

        Returns False when it could not be recorded: the task then stays
        running in the database until close_abandoned() closes it.
        """
        delays = self.finish_retry_delays
        attempt = 0
        while True:
            try:
                self._write_outcome(task_id, outcome)
                return True
            except Exception:
                if attempt == len(delays) or self._stopping:
                    log.exception(
                        "could not record the result of wake task %s (%s); it is closed "
                        "as interrupted once its deadline has passed",
                        task_id,
                        outcome.status,
                    )
                    return False
                log.warning(
                    "recording the result of wake task %s failed; retrying in %gs",
                    task_id,
                    delays[attempt],
                    exc_info=True,
                )
            time.sleep(delays[attempt])
            attempt += 1
            if self._stopping:
                # The engine is about to be disposed; fail_interrupted() closes
                # the task on the next start.
                log.warning("gave up recording the result of wake task %s: stopping", task_id)
                return False

    def _write_outcome(self, task_id: int, outcome: Outcome) -> None:
        with self._state.session_factory.begin() as session:
            task = session.get(Task, task_id)
            if task is None:  # the device was deleted meanwhile
                return
            task.status = outcome.status
            task.success_reason = outcome.success_reason
            task.error_code = outcome.error_code
            task.result_message = outcome.message
            task.completed_at = utcnow()

    def close_abandoned(self, session, device_id: int) -> int:
        """Close wake tasks of a device that are past their deadline and that no
        runner of this process is working on: their result was never recorded
        (see _finish). Returns how many; the caller commits."""
        now = utcnow()
        tasks = session.scalars(
            select(Task).where(
                Task.device_id == device_id,
                Task.action == ACTION_WOL,
                Task.status.in_(ACTIVE_TASK_STATUSES),
            )
        ).all()
        closed = 0
        for task in tasks:
            if task.id in self._running_ids or task.deadline_at is None or task.deadline_at > now:
                continue
            log.warning("closing wake task %s: past its deadline with no result", task.id)
            task.status = TASK_FAILED
            task.error_code = ERROR_INTERRUPTED
            task.result_message = "喚醒的結果沒有記錄下來（例如資料庫忙碌），結果不明"
            task.completed_at = now
            closed += 1
        return closed

    # ---------- lifecycle ----------

    def fail_interrupted(self) -> int:
        """Close tasks a previous run of the server left unfinished."""
        with self._state.session_factory.begin() as session:
            result = session.execute(
                update(Task)
                .where(Task.status.in_(ACTIVE_TASK_STATUSES))
                .values(
                    status=TASK_FAILED,
                    error_code=ERROR_INTERRUPTED,
                    result_message="伺服器在任務進行中重新啟動，結果不明",
                    completed_at=utcnow(),
                )
            )
            return result.rowcount

    async def shutdown(self) -> None:
        # A result still being retried is given up on: fail_interrupted() closes it.
        self._stopping = True
        for runner in list(self._running):
            runner.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)
