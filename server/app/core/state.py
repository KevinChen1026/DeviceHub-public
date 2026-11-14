"""In-memory device state with batched persistence (plan 4.4).

A heartbeat arrives every ~15 seconds per device. Writing each one to SQLite
would mean a microSD write per heartbeat, so heartbeats only update this store
and `flush()` persists every dirty device in a single transaction.

Metrics are averaged the same way: heartbeats collect samples in a window per
device, and `flush()` writes one `metrics` row per window (plan 4.2, 9.5).

The store also owns the overall status (plan 5.3). It is re-evaluated when a
heartbeat arrives and on every monitor tick; each change is queued as a
transition, which the caller flushes right away.
"""

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from statistics import fmean

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import status as st
from app.models import ApiToken, Device, DeviceStatus, Metric, StatusHistory
from devicehub_shared import DiskUsage, Heartbeat, Metrics

log = logging.getLogger(__name__)


@dataclass
class LiveDevice:
    last_seen_at: datetime | None = None
    agent_version: str | None = None
    protocol_version: int | None = None
    hostname: str | None = None
    os_name: str | None = None
    os_version: str | None = None
    # Latest heartbeat's metrics. History is in the metrics table.
    metrics: Metrics | None = None
    # Latest disk report; agents send one every few minutes.
    disks: list[DiskUsage] | None = None
    disks_at: datetime | None = None

    expects_agent: bool = True
    probe_enabled: bool = False
    # st.NET_OK / st.NET_FAIL, or None while there is no verdict.
    network_status: str | None = None
    consecutive_failures: int = 0
    last_probe_at: datetime | None = None
    agent_status: str = st.AGENT_UNKNOWN
    overall_status: str = st.UNKNOWN
    status_reason: str = st.REASON_NO_DATA
    status_changed_at: datetime | None = None
    last_success_at: datetime | None = None
    last_failure_at: datetime | None = None

    dirty: bool = False


@dataclass
class MetricWindow:
    """Heartbeat metrics received since the last flush, for one device."""

    last_at: datetime
    samples: list[Metrics] = field(default_factory=list)
    disks: list[DiskUsage] | None = None

    def merge_older(self, older: "MetricWindow") -> None:
        """Put back a window whose flush failed in front of this newer one."""
        self.samples[:0] = older.samples
        if self.disks is None:
            self.disks = older.disks

    def to_row(self, device_id: int) -> Metric:
        samples = self.samples
        rx = [m.net_rx_bps for m in samples if m.net_rx_bps is not None]
        tx = [m.net_tx_bps for m in samples if m.net_tx_bps is not None]
        temp = [m.cpu_temp_c for m in samples if m.cpu_temp_c is not None]
        write = [m.disk_write_bps for m in samples if m.disk_write_bps is not None]
        return Metric(
            device_id=device_id,
            collected_at=self.last_at,
            sample_count=len(samples),
            cpu_percent=fmean(m.cpu_percent for m in samples),
            ram_used_bytes=round(fmean(m.ram_used_bytes for m in samples)),
            ram_total_bytes=samples[-1].ram_total_bytes,
            net_rx_bps=fmean(rx) if rx else None,
            net_tx_bps=fmean(tx) if tx else None,
            cpu_temp_c=fmean(temp) if temp else None,
            disk_write_bps=fmean(write) if write else None,
            extra=(
                {"disks": [d.model_dump() for d in self.disks]} if self.disks is not None else None
            ),
        )


@dataclass(frozen=True)
class MonitoredDevice:
    """What a monitor tick knows about one enabled device."""

    device_id: int
    expects_agent: bool
    # None: no probe target configured. Otherwise whether the TCP connect worked.
    reachable: bool | None


@dataclass(frozen=True)
class Transition:
    device_id: int
    from_status: str
    to_status: str
    reason: str
    changed_at: datetime


class StateStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._devices: dict[int, LiveDevice] = {}
        self._token_last_used: dict[int, datetime] = {}
        self._transitions: list[Transition] = []
        self._windows: dict[int, MetricWindow] = {}

    def load(self, session_factory: sessionmaker[Session]) -> None:
        """Restore the last persisted state after a restart."""
        with session_factory() as session:
            rows = session.scalars(select(DeviceStatus)).all()
            changed = dict(
                session.execute(
                    select(StatusHistory.device_id, func.max(StatusHistory.changed_at)).group_by(
                        StatusHistory.device_id
                    )
                ).all()
            )
        with self._lock:
            for row in rows:
                self._devices[row.device_id] = LiveDevice(
                    last_seen_at=row.last_seen_at,
                    agent_version=row.agent_version,
                    protocol_version=row.protocol_version,
                    network_status=row.network_status,
                    consecutive_failures=row.consecutive_failures,
                    last_probe_at=row.last_health_check_at,
                    agent_status=row.agent_status or st.AGENT_UNKNOWN,
                    overall_status=row.overall_status,
                    status_reason=row.failure_reason or st.REASON_NO_DATA,
                    status_changed_at=_as_utc(changed.get(row.device_id)),
                    last_success_at=row.last_success_at,
                    last_failure_at=row.last_failure_at,
                )

    def record_heartbeat(
        self, device_id: int, token_id: int, heartbeat: Heartbeat, received_at: datetime
    ) -> bool:
        """Store a heartbeat. Returns True when it changed the overall status."""
        # received_at is the server clock: agent clocks are not trusted (plan 9.0).
        with self._lock:
            self._token_last_used[token_id] = received_at
            return self._record(device_id, heartbeat, received_at)

    def record_self_report(self, device_id: int, report: Heartbeat, collected_at: datetime) -> bool:
        """Store what the server collected about its own device (plan 10.2).

        Handled like a heartbeat, but nothing was sent and no token was used.
        Returns True when it changed the overall status.
        """
        with self._lock:
            live = self._devices.setdefault(device_id, LiveDevice())
            # Collecting in-process is this device's agent, whatever its type,
            # and it is never probed: the monitor may not have said so yet.
            live.expects_agent = True
            if live.network_status is not None or live.consecutive_failures:
                live.network_status = None
                live.consecutive_failures = 0
            live.probe_enabled = False
            return self._record(device_id, report, collected_at)

    def _record(self, device_id: int, heartbeat: Heartbeat, received_at: datetime) -> bool:
        """Caller holds the lock."""
        live = self._devices.setdefault(device_id, LiveDevice())
        live.last_seen_at = received_at
        live.agent_version = heartbeat.agent_version
        live.protocol_version = heartbeat.protocol_version
        live.hostname = heartbeat.hostname
        live.os_name = heartbeat.os_name
        live.os_version = heartbeat.os_version
        live.metrics = heartbeat.metrics
        if heartbeat.metrics is not None:
            window = self._windows.setdefault(device_id, MetricWindow(received_at))
            window.last_at = received_at
            window.samples.append(heartbeat.metrics)
            if heartbeat.metrics.disks is not None:
                window.disks = heartbeat.metrics.disks
                live.disks = heartbeat.metrics.disks
                live.disks_at = received_at
        live.agent_status = st.AGENT_OK
        live.dirty = True
        return self._evaluate(device_id, live, received_at)

    def apply_checks(
        self,
        devices: Iterable[MonitoredDevice],
        now: datetime,
        agent_timeout_s: float,
        offline_after_failures: int,
    ) -> int:
        """Fold one round of probe results in. Returns the number of status changes."""
        changes = 0
        with self._lock:
            for device in devices:
                live = self._devices.setdefault(device.device_id, LiveDevice())
                live.expects_agent = device.expects_agent
                live.probe_enabled = device.reachable is not None
                if device.reachable is None:
                    live.network_status = None
                    live.consecutive_failures = 0
                else:
                    live.last_probe_at = now
                    if device.reachable:
                        live.network_status = st.NET_OK
                        live.consecutive_failures = 0
                    else:
                        # One lost probe is not an outage (plan 5.3): keep the
                        # previous verdict until enough failures pile up.
                        live.consecutive_failures += 1
                        if live.consecutive_failures >= offline_after_failures:
                            live.network_status = st.NET_FAIL
                    live.dirty = True
                agent = st.agent_state(live.last_seen_at, now, agent_timeout_s)
                if agent != live.agent_status:
                    live.agent_status = agent
                    live.dirty = True
                changes += self._evaluate(device.device_id, live, now)
        return changes

    def _evaluate(self, device_id: int, live: LiveDevice, now: datetime) -> bool:
        """Recompute the overall status. Caller holds the lock."""
        overall, reason = st.evaluate(live.network_status, live.agent_status, live.expects_agent)
        if overall == st.ONLINE:
            live.last_success_at = now
        elif overall != st.UNKNOWN:
            live.last_failure_at = now
        if reason != live.status_reason:
            live.status_reason = reason
            live.dirty = True
        if overall == live.overall_status:
            return False
        self._transitions.append(Transition(device_id, live.overall_status, overall, reason, now))
        live.overall_status = overall
        live.status_changed_at = now
        live.dirty = True
        return True

    def forget(self, device_id: int, token_ids: Iterable[int] = ()) -> None:
        """Drop everything held in memory for a device that was deleted."""
        with self._lock:
            self._devices.pop(device_id, None)
            self._windows.pop(device_id, None)
            self._transitions = [t for t in self._transitions if t.device_id != device_id]
            for token_id in token_ids:
                self._token_last_used.pop(token_id, None)

    def forget_token(self, token_id: int) -> None:
        with self._lock:
            self._token_last_used.pop(token_id, None)

    def token_last_used(self) -> dict[int, datetime]:
        """Token uses seen since the last flush (newer than the database)."""
        with self._lock:
            return dict(self._token_last_used)

    def get(self, device_id: int) -> LiveDevice | None:
        with self._lock:
            live = self._devices.get(device_id)
            return replace(live) if live else None

    def flush(self, session_factory: sessionmaker[Session]) -> int:
        """Persist every dirty device in one transaction. Returns the count written."""
        with self._lock:
            pending = {i: replace(d) for i, d in self._devices.items() if d.dirty}
            tokens = dict(self._token_last_used)
            transitions = list(self._transitions)
            windows = self._windows
            self._windows = {}
            for device in self._devices.values():
                device.dirty = False
            self._token_last_used.clear()
            self._transitions.clear()

        if not pending and not tokens and not transitions and not windows:
            return 0

        try:
            with session_factory.begin() as session:
                known = {
                    i: session.get(Device, i)
                    for i in {*pending, *windows, *(t.device_id for t in transitions)}
                }
                for device_id, live in pending.items():
                    device = known[device_id]
                    if device is None:  # deleted since the heartbeat arrived
                        continue
                    for field in ("hostname", "os_name", "os_version"):
                        value = getattr(live, field)
                        if value is not None and getattr(device, field) != value:
                            setattr(device, field, value)
                    status = session.get(DeviceStatus, device_id)
                    if status is None:
                        status = DeviceStatus(device_id=device_id)
                        session.add(status)
                    status.overall_status = live.overall_status
                    status.network_status = live.network_status
                    status.agent_status = live.agent_status
                    status.last_seen_at = live.last_seen_at
                    status.last_success_at = live.last_success_at
                    status.last_failure_at = live.last_failure_at
                    status.failure_reason = live.status_reason
                    status.consecutive_failures = live.consecutive_failures
                    status.last_health_check_at = live.last_probe_at
                    status.agent_version = live.agent_version
                    status.protocol_version = live.protocol_version
                for transition in transitions:
                    if known[transition.device_id] is None:
                        continue
                    session.add(
                        StatusHistory(
                            device_id=transition.device_id,
                            from_status=transition.from_status,
                            to_status=transition.to_status,
                            reason=transition.reason,
                            changed_at=transition.changed_at,
                        )
                    )
                for device_id, window in windows.items():
                    if known[device_id] is not None:
                        session.add(window.to_row(device_id))
                for token_id, used_at in tokens.items():
                    token = session.get(ApiToken, token_id)
                    if token is not None:
                        token.last_used_at = used_at
        except Exception:
            # Keep the data for the next attempt instead of dropping it.
            with self._lock:
                for device_id in pending:
                    if device_id in self._devices:
                        self._devices[device_id].dirty = True
                for token_id, used_at in tokens.items():
                    self._token_last_used.setdefault(token_id, used_at)
                self._transitions[:0] = transitions
                for device_id, window in windows.items():
                    newer = self._windows.get(device_id)
                    if newer is None:
                        self._windows[device_id] = window
                    else:
                        newer.merge_older(window)
            log.exception("failed to flush device state to the database")
            raise
        return len(pending)


def _as_utc(value: datetime | str | None) -> datetime | None:
    # An aggregate bypasses the UTCDateTime column type, so SQLite hands back a
    # string or a naive datetime.
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
