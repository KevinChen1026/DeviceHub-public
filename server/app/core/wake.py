"""Wake-on-LAN as a tracked task (plan 6.1).

Sending the magic packet proves nothing: the task succeeds only once the device
answers on its probe port or its agent reports, and times out otherwise. The
packet and the waiting are ported from power_bot (`send_magic_packet`,
`wait_until_online`).
"""

import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select

from app.core.audit import AUDIT_WAKE_REQUESTED, record
from app.core.monitor import expects_agent, tcp_probe
from app.core.monitor import probe_host as monitor_probe_host
from app.core.taskguard import Outcome, TaskGuard, TaskRecorder, action_label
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
REASON_ALREADY_ONLINE = "already_online"
REASON_PROBE_PORT = "probe_port"
REASON_AGENT_HEARTBEAT = "agent_heartbeat"

ERROR_TIMEOUT = "timeout"
ERROR_SEND_FAILED = "send_failed"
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


class WakeService(TaskRecorder):
    """Creates wake tasks and runs them on the server's event loop."""

    kind = "wake"

    def __init__(
        self,
        state,
        probe: Probe = tcp_probe,
        send: Send = send_magic_packet,
        guard: TaskGuard | None = None,
    ) -> None:
        super().__init__(state, guard)
        # Replaceable so tests neither send packets nor open connections.
        self.probe = probe
        self.send = send
        self.packet_gap_s = PACKET_GAP_S
        self._running: set[asyncio.Task] = set()

    # ---------- requesting ----------

    async def request(self, device_id: int, requested_by: str, source: str) -> tuple[Task, bool]:
        """Start waking a device. Returns (task, created).

        While a wake of the same device is still running, that task is returned
        and nothing new starts. Raises LookupError for an unknown device and
        WakeUnavailable when the device is not set up for it. A request that is
        cancelled meanwhile (the client gone) still starts what it created.
        """
        return await self._detached(self._start(device_id, requested_by, source))

    async def _start(self, device_id: int, requested_by: str, source: str) -> tuple[Task, bool]:
        task, target = await asyncio.to_thread(self._create, device_id, requested_by, source)
        if target is not None:
            runner = asyncio.create_task(self._run(task.id, target))
            self._running.add(runner)
            runner.add_done_callback(self._running.discard)
        return task, target is not None

    def _budget_s(self) -> float:
        """How long a wake may take before close_abandoned() may close it: the
        first probe, the packets, the wait, and one more pause and probe that
        can start just before the wait ends."""
        settings = self._state.settings
        return (
            2 * settings.probe_timeout_s
            + (PACKET_COUNT - 1) * self.packet_gap_s
            + settings.wol_timeout_s
            + settings.wol_probe_interval_s
            + self._slack_s()
        )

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
            # One remote task per device: not while a power action is running.
            busy = self.guard.active(session, device_id, other_than=ACTION_WOL)
            if busy is not None:
                raise WakeUnavailable(
                    f"這台設備正在執行{action_label(busy.action)}，等它結束再喚醒"
                )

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
                deadline_at=now + timedelta(seconds=self._budget_s()),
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
            # Under the lock that close_abandoned() runs under: from here no
            # other request takes the task for abandoned.
            self._running_ids.add(task.id)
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

    # ---------- lifecycle ----------

    async def shutdown(self) -> None:
        # A result still being retried is given up on: fail_interrupted() closes it.
        self._stopping = True
        pending = [*self._steps, *self._running]
        for step in pending:
            step.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
