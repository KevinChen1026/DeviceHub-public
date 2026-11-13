"""In-memory device state with batched persistence (plan 4.4).

A heartbeat arrives every ~15 seconds per device. Writing each one to SQLite
would mean a microSD write per heartbeat, so heartbeats only update this store
and `flush()` persists every dirty device in a single transaction.

The store also owns the overall status (plan 5.3). It is re-evaluated when a
heartbeat arrives and on every monitor tick; each change is queued as a
transition, which the caller flushes right away.
"""

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import status as st
from app.models import ApiToken, Device, DeviceStatus, StatusHistory
from devicehub_shared import Heartbeat, Metrics

log = logging.getLogger(__name__)


@dataclass
class LiveDevice:
    last_seen_at: datetime | None = None
    agent_version: str | None = None
    protocol_version: int | None = None
    hostname: str | None = None
    os_name: str | None = None
    os_version: str | None = None
    # Not persisted yet: the metrics table arrives with history (Phase 1/2).
    metrics: Metrics | None = None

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
            live = self._devices.setdefault(device_id, LiveDevice())
            live.last_seen_at = received_at
            live.agent_version = heartbeat.agent_version
            live.protocol_version = heartbeat.protocol_version
            live.hostname = heartbeat.hostname
            live.os_name = heartbeat.os_name
            live.os_version = heartbeat.os_version
            live.metrics = heartbeat.metrics
            live.agent_status = st.AGENT_OK
            live.dirty = True
            self._token_last_used[token_id] = received_at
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
            for device in self._devices.values():
                device.dirty = False
            self._token_last_used.clear()
            self._transitions.clear()

        if not pending and not tokens and not transitions:
            return 0

        try:
            with session_factory.begin() as session:
                known = {
                    i: session.get(Device, i)
                    for i in {*pending, *(t.device_id for t in transitions)}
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
