"""In-memory device state with batched persistence (plan 4.4).

A heartbeat arrives every ~15 seconds per device. Writing each one to SQLite
would mean a microSD write per heartbeat, so heartbeats only update this store
and `flush()` persists every dirty device in a single transaction.

Metrics are averaged the same way: heartbeats collect samples in a window per
device, and `flush()` writes one `metrics` row per window (plan 4.2, 9.5).

The store also owns the overall status (plan 5.3). It is re-evaluated when a
heartbeat arrives and on every monitor tick; each change is queued as a
transition, which the caller flushes right away. A change of reason alone
(offline because the agent stopped, then because nothing answers at all) is
a transition too, with the same status on both sides.

A deleted device is remembered (`forget`), so that a monitor tick or heartbeat
already under way when it was deleted cannot bring its entry back.

A `last_seen_at` loaded after a restart is as old as the downtime, and says
nothing about whether the agent is still running. For one `agent_timeout_s`
after loading (on the monotonic clock, so a clock set at boot does not end it
early) such a device keeps its loaded status until a heartbeat arrives: an
agent that simply resumes leaves no offline/online pair in the history. The
same holds for a device switched back on after being disabled, and for one
the monitor sees for the first time (just registered); both start from
unknown. `shown()` reports a device held like this as unknown, and once the
grace period is over shows the verdict the next monitor tick will reach.

A device this server put to sleep or shut down (`mark_powered_off`) is offline
(reason powered_off) from the moment the power task saw it go, instead of
looking half alive while the probe verdict and the agent timeout catch up. It
stays so until it is back: a probe answers and the agent reports, or either
one keeps doing so for an agent timeout.

Enabling or disabling a device, or changing its settings, while a monitor tick
or a self-report is under way makes that tick skip the device
(`switch_marks`): what it read from the database before the change no longer
holds.

`flush()` calls are serialised (`_flush_lock`): two at once (the periodic one
and one a status change triggers) could otherwise commit an older snapshot of
a device after a newer one.
"""

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from statistics import fmean

from sqlalchemy import exc as sa_exc
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import status as st
from app.models import ApiToken, Device, DeviceStatus, Metric, StatusHistory
from devicehub_shared import DiskUsage, Heartbeat, Metrics

log = logging.getLogger(__name__)

# What may pile up in memory while flushes keep failing. Beyond this the oldest
# goes first. A window normally holds a minute of heartbeats (4 at 15 s); 240
# is an hour. Transitions are only a handful per device per day.
MAX_WINDOW_SAMPLES = 240
MAX_PENDING_TRANSITIONS = 1000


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

    # Not monitored (devices.enabled is off): status unknown, reason disabled.
    disabled: bool = False
    # Monitoring (re)started without a heartbeat since: a stale last_seen_at is
    # not held against the agent until the grace period from `grace_from` (on
    # the store's monotonic clock) has run out. Cleared by a heartbeat.
    awaiting_heartbeat: bool = False
    grace_from: float | None = None

    # Put to sleep or shut down by this server and not back yet (see
    # mark_powered_off). Restored after a restart from the stored reason.
    powered_off: bool = False
    # While powered_off: when a probe first answered again (monotonic clock),
    # and when the first heartbeat after it arrived.
    probe_back_at: float | None = None
    heard_since: datetime | None = None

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

    def trim(self) -> int:
        """Drop the oldest samples beyond the cap. Returns how many were dropped."""
        excess = len(self.samples) - MAX_WINDOW_SAMPLES
        if excess <= 0:
            return 0
        del self.samples[:excess]
        return excess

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
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        # Measures grace periods only; replaceable in tests.
        self._clock = clock
        self._lock = threading.Lock()
        # Held for a whole flush, I/O included; never while waiting for _lock
        # elsewhere, and _lock is never held while waiting for this one.
        self._flush_lock = threading.Lock()
        self._devices: dict[int, LiveDevice] = {}
        self._token_last_used: dict[int, datetime] = {}
        self._transitions: list[Transition] = []
        self._windows: dict[int, MetricWindow] = {}
        # Devices deleted while the server runs. Ignored from then on, unless
        # the database hands the id to a new device (checked in flush).
        self._forgotten: set[int] = set()
        # Bumped whenever a device is enabled, disabled or its settings change.
        # A monitor tick or self-report compares them with what it saw before
        # reading the database (switch_marks), to skip what it read too early.
        self._switches: dict[int, int] = {}
        # Dropped by the caps since the last flush, logged there in one line.
        self._dropped_samples = 0
        self._dropped_transitions = 0

    def load(self, session_factory: sessionmaker[Session]) -> None:
        """Restore the last persisted state after a restart."""
        with session_factory() as session:
            rows = session.scalars(select(DeviceStatus)).all()
            # Since when the overall status holds: rows where only the reason
            # changed (from_status == to_status) do not count.
            changed = dict(
                session.execute(
                    select(StatusHistory.device_id, func.max(StatusHistory.changed_at))
                    .where(StatusHistory.from_status != StatusHistory.to_status)
                    .group_by(StatusHistory.device_id)
                ).all()
            )
        loaded_at = self._clock()
        with self._lock:
            for row in rows:
                agent = row.agent_status or st.AGENT_UNKNOWN
                disabled = row.failure_reason == st.REASON_DISABLED
                powered_off = row.failure_reason == st.REASON_POWERED_OFF
                # Only an agent last known to report can be wrongly timed out;
                # so can one never heard from that had no verdict yet (just
                # registered, still in its first grace period). A device this
                # server turned off already has its verdict.
                never_heard = (
                    row.last_seen_at is None
                    and row.overall_status == st.UNKNOWN
                    and (row.failure_reason or st.REASON_NO_DATA) == st.REASON_NO_DATA
                )
                awaiting = (agent == st.AGENT_OK or never_heard) and not (disabled or powered_off)
                self._devices[row.device_id] = LiveDevice(
                    last_seen_at=row.last_seen_at,
                    agent_version=row.agent_version,
                    protocol_version=row.protocol_version,
                    network_status=row.network_status,
                    consecutive_failures=row.consecutive_failures,
                    last_probe_at=row.last_health_check_at,
                    agent_status=agent,
                    overall_status=row.overall_status,
                    status_reason=row.failure_reason or st.REASON_NO_DATA,
                    status_changed_at=_as_utc(changed.get(row.device_id)),
                    last_success_at=row.last_success_at,
                    last_failure_at=row.last_failure_at,
                    disabled=disabled,
                    awaiting_heartbeat=awaiting,
                    grace_from=loaded_at,
                    powered_off=powered_off,
                )

    def record_heartbeat(
        self, device_id: int, token_id: int, heartbeat: Heartbeat, received_at: datetime
    ) -> bool:
        """Store a heartbeat. Returns True when it changed the status or its reason."""
        # received_at is the server clock: agent clocks are not trusted (plan 9.0).
        with self._lock:
            # A heartbeat authenticated just before its device was deleted.
            if device_id in self._forgotten or self._is_disabled(device_id):
                return False
            self._token_last_used[token_id] = received_at
            return self._record(device_id, heartbeat, received_at)

    def record_self_report(
        self,
        device_id: int,
        report: Heartbeat,
        collected_at: datetime,
        switches: Mapping[int, int] | None = None,
    ) -> bool:
        """Store what the server collected about its own device (plan 10.2).

        Handled like a heartbeat, but nothing was sent and no token was used.
        Returns True when it changed the overall status. `switches` are the
        switch_marks() taken before the device was looked up: a report for a
        device changed since (no longer the server, disabled) is dropped.
        """
        with self._lock:
            if device_id in self._forgotten or self._is_disabled(device_id):
                return False
            if self._switched_since(device_id, switches):
                return False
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
        """Caller holds the lock and has checked the device was not forgotten."""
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
            self._dropped_samples += window.trim()
            if heartbeat.metrics.disks is not None:
                window.disks = heartbeat.metrics.disks
                live.disks = heartbeat.metrics.disks
                live.disks_at = received_at
        live.agent_status = st.AGENT_OK
        live.awaiting_heartbeat = False
        live.dirty = True
        if live.powered_off and live.heard_since is None:
            live.heard_since = received_at
        self._settle_power_off(live, None)
        return self._evaluate(device_id, live, received_at)

    def _is_disabled(self, device_id: int) -> bool:
        """Caller holds the lock.

        A report authenticated just before its device was disabled must not
        bring the status back. One for a device switched on again outside the
        dashboard (CLI) is dropped until the next monitor tick notices.
        """
        live = self._devices.get(device_id)
        return live is not None and live.disabled

    def apply_checks(
        self,
        devices: Iterable[MonitoredDevice],
        now: datetime,
        agent_timeout_s: float,
        offline_after_failures: int,
        switches: Mapping[int, int] | None = None,
    ) -> int:
        """Fold one round of probe results in. Returns the number of status changes.

        `switches` are the switch_marks() taken before the device list was read.
        """
        changes = 0
        with self._lock:
            for device in devices:
                # The device list was read before probing, which can take
                # seconds: the device may have been deleted, disabled, enabled
                # or changed since. Its next tick sees it as it is now.
                if device.device_id in self._forgotten:
                    continue
                if self._switched_since(device.device_id, switches):
                    continue
                live = self._devices.get(device.device_id)
                if live is None:
                    # First seen (just registered): its agent gets the same
                    # grace period to send a first heartbeat as after a restart,
                    # instead of being called silent on the very first probe.
                    live = self._devices[device.device_id] = LiveDevice(
                        awaiting_heartbeat=True, grace_from=self._clock()
                    )
                if live.disabled:
                    self._resume(live)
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
                        if live.powered_off and live.probe_back_at is None:
                            live.probe_back_at = self._clock()
                    else:
                        # One lost probe is not an outage (plan 5.3): keep the
                        # previous verdict until enough failures pile up.
                        live.consecutive_failures += 1
                        if live.consecutive_failures >= offline_after_failures:
                            live.network_status = st.NET_FAIL
                    live.dirty = True
                # A device without an agent (a NAS, or one changed to that type)
                # keeps no agent state from heartbeats it may once have sent.
                agent = (
                    st.agent_state(live.last_seen_at, now, agent_timeout_s)
                    if device.expects_agent
                    else st.AGENT_UNKNOWN
                )
                if agent != st.AGENT_OK and self._in_grace(live, agent_timeout_s):
                    # Keep the status as it is until a heartbeat or the end of
                    # the grace period settles it; the probe result is kept.
                    continue
                if agent != live.agent_status:
                    live.agent_status = agent
                    live.dirty = True
                self._settle_power_off(live, agent_timeout_s)
                changes += self._evaluate(device.device_id, live, now)
        return changes

    def _switched_since(self, device_id: int, switches: Mapping[int, int] | None) -> bool:
        """Caller holds the lock."""
        if switches is None:
            return False
        return self._switches.get(device_id, 0) != switches.get(device_id, 0)

    def switch_marks(self) -> dict[int, int]:
        """Take before reading devices from the database; hand to apply_checks,
        mark_disabled or record_self_report, which then skip a device that was
        switched on or off or changed in between."""
        with self._lock:
            return dict(self._switches)

    def note_switch(self, device_id: int) -> None:
        """A device's settings were changed (after the commit): a monitor tick
        or self-report that read it before must not apply what it found."""
        with self._lock:
            self._bump(device_id)

    def _bump(self, device_id: int) -> None:
        """Caller holds the lock."""
        self._switches[device_id] = self._switches.get(device_id, 0) + 1

    def mark_powered_off(self, device_id: int, now: datetime) -> bool:
        """A sleep or shutdown of this server saw the device go offline.

        From now on it is offline (reason powered_off), not partial while the
        monitor's probe verdict and the agent timeout catch up, until it is
        back (see _settle_power_off). The power task's own probes failed, so
        the network verdict is set to failed as well. Returns True when the
        status or its reason changed.
        """
        with self._lock:
            live = self._devices.get(device_id)
            if live is None or live.disabled or device_id in self._forgotten:
                return False
            live.powered_off = True
            live.probe_back_at = None
            live.heard_since = None
            # A monitor tick under way may hold a probe that answered just
            # before the device went: it must not count as the device back.
            self._bump(device_id)
            # The verdict is in; the grace period after a restart no longer applies.
            live.awaiting_heartbeat = False
            if live.network_status != st.NET_FAIL:
                live.network_status = st.NET_FAIL
            live.dirty = True
            return self._evaluate(device_id, live, now)

    def _settle_power_off(self, live: LiveDevice, agent_timeout_s: float | None) -> None:
        """End powered_off once the device is back. Caller holds the lock.

        Back means: a probe answered or a heartbeat arrived after it was turned
        off, and either both say it runs (online), or the one that came back
        kept at it for an agent timeout (the other one may be broken: the device
        is then shown as it is, partial). A heartbeat sent while the device was
        still shutting down is not enough on its own. Without `agent_timeout_s`
        (a heartbeat, not a monitor tick) only the first rule is applied.
        """
        if not live.powered_off:
            return
        if live.probe_back_at is None and live.heard_since is None:
            return
        overall, _ = st.evaluate(live.network_status, live.agent_status, live.expects_agent)
        if overall == st.ONLINE:
            # Both answer (or the one this device has).
            self._clear_power_off(live)
            return
        if agent_timeout_s is None:
            return
        if live.probe_back_at is not None and (
            self._clock() - live.probe_back_at >= agent_timeout_s
        ):
            if live.network_status == st.NET_OK:
                self._clear_power_off(live)
                return
            live.probe_back_at = None  # gone again
        if live.heard_since is not None:
            if live.agent_status != st.AGENT_OK:
                live.heard_since = None  # went silent again
            elif (live.last_seen_at - live.heard_since).total_seconds() >= agent_timeout_s:
                self._clear_power_off(live)

    @staticmethod
    def _clear_power_off(live: LiveDevice) -> None:
        live.powered_off = False
        live.probe_back_at = None
        live.heard_since = None
        live.dirty = True

    def _in_grace(self, live: LiveDevice, agent_timeout_s: float) -> bool:
        """Whether a missing heartbeat is not yet held against the agent.

        Caller holds the lock. Ends the grace period once it has run out.
        """
        if not live.awaiting_heartbeat:
            return False
        if (
            live.expects_agent
            and live.grace_from is not None
            and self._clock() - live.grace_from < agent_timeout_s
        ):
            return True
        live.awaiting_heartbeat = False
        return False

    def mark_disabled(
        self,
        device_ids: Iterable[int],
        now: datetime,
        switches: Mapping[int, int] | None = None,
    ) -> int:
        """Stop tracking devices that are no longer monitored.

        Each one moves to unknown (reason disabled) with one transition, and
        what was last measured is dropped. Returns the number of status changes.
        `switches`: as for apply_checks.
        """
        changes = 0
        with self._lock:
            for device_id in device_ids:
                if device_id in self._forgotten or self._switched_since(device_id, switches):
                    continue
                tracked = device_id in self._devices
                live = self._devices.setdefault(device_id, LiveDevice())
                if live.disabled:
                    continue
                self._bump(device_id)
                live.disabled = True
                live.awaiting_heartbeat = False
                live.grace_from = None
                self._clear_power_off(live)
                live.network_status = None
                live.consecutive_failures = 0
                live.agent_status = st.AGENT_UNKNOWN
                live.metrics = None
                live.dirty = True
                # Already unknown (no data yet) is still a change of reason, but
                # not for a device never tracked before (created disabled).
                if live.overall_status != st.UNKNOWN or (
                    tracked and live.status_reason != st.REASON_DISABLED
                ):
                    self._transitions.append(
                        Transition(
                            device_id, live.overall_status, st.UNKNOWN, st.REASON_DISABLED, now
                        )
                    )
                    self._trim_transitions()
                    if live.overall_status != st.UNKNOWN:
                        live.overall_status = st.UNKNOWN
                        live.status_changed_at = now
                    changes += 1
                live.status_reason = st.REASON_DISABLED
        return changes

    def mark_enabled(self, device_id: int) -> None:
        """A disabled device is monitored again: it starts from unknown, with the
        same grace period for its agent as after a restart. A monitor tick does
        this too; calling it at once lets the next heartbeat through."""
        with self._lock:
            if device_id in self._forgotten:
                return
            # Even when there is nothing to resume: a monitor tick that read the
            # device as disabled must not disable it again.
            self._bump(device_id)
            live = self._devices.get(device_id)
            if live is not None and live.disabled:
                self._resume(live)

    def _resume(self, live: LiveDevice) -> None:
        """Caller holds the lock."""
        live.disabled = False
        self._clear_power_off(live)
        live.status_reason = st.REASON_NO_DATA
        live.awaiting_heartbeat = True
        live.grace_from = self._clock()
        live.dirty = True

    def shown(self, device_id: int, now: datetime, agent_timeout_s: float) -> LiveDevice | None:
        """A copy of the device as the dashboard should show it.

        While the agent is in its grace period with a stale last heartbeat, the
        held status is not a verdict: the device is shown as unknown (no data
        yet) until a heartbeat arrives or the grace period ends. Once it has
        ended, and until the next monitor tick settles it, the device is shown
        as that tick will find it, not with the status held from before.
        """
        with self._lock:
            live = self._devices.get(device_id)
            if live is None:
                return None
            copy = replace(live)
            agent = st.agent_state(live.last_seen_at, now, agent_timeout_s)
            held = (
                live.awaiting_heartbeat
                and live.expects_agent
                and live.grace_from is not None
                and agent != st.AGENT_OK
            )
            in_grace = held and self._clock() - live.grace_from < agent_timeout_s
        if in_grace:
            copy.agent_status = st.AGENT_UNKNOWN
            copy.overall_status, copy.status_reason = st.evaluate(
                None, st.AGENT_UNKNOWN, expects_agent=True
            )
        elif held:
            copy.agent_status = agent
            copy.overall_status, copy.status_reason = st.evaluate(
                copy.network_status, agent, expects_agent=True, powered_off=copy.powered_off
            )
        return copy

    def _evaluate(self, device_id: int, live: LiveDevice, now: datetime) -> bool:
        """Recompute the overall status. Caller holds the lock.

        Returns True when the status or only its reason changed; either is
        queued as a transition (a reason-only one has from_status == to_status),
        so the history never shows a stale reason. `status_changed_at` follows
        the overall status alone.
        """
        overall, reason = st.evaluate(
            live.network_status, live.agent_status, live.expects_agent, live.powered_off
        )
        if overall == st.ONLINE:
            live.last_success_at = now
        elif overall != st.UNKNOWN:
            live.last_failure_at = now
        if overall == live.overall_status and reason == live.status_reason:
            return False
        self._transitions.append(Transition(device_id, live.overall_status, overall, reason, now))
        self._trim_transitions()
        if overall != live.overall_status:
            live.overall_status = overall
            live.status_changed_at = now
        live.status_reason = reason
        live.dirty = True
        return True

    def _trim_transitions(self) -> None:
        """Caller holds the lock."""
        excess = len(self._transitions) - MAX_PENDING_TRANSITIONS
        if excess > 0:
            del self._transitions[:excess]
            self._dropped_transitions += excess

    def forget(self, device_id: int, token_ids: Iterable[int] = ()) -> None:
        """Drop everything held in memory for a device that was deleted.

        Call it after the deletion is committed. Heartbeats and monitor results
        that arrive for the device afterwards are ignored.
        """
        with self._lock:
            self._forget(device_id)
            for token_id in token_ids:
                self._token_last_used.pop(token_id, None)

    def _forget(self, device_id: int) -> None:
        """Caller holds the lock."""
        self._forgotten.add(device_id)
        self._devices.pop(device_id, None)
        self._windows.pop(device_id, None)
        self._transitions = [t for t in self._transitions if t.device_id != device_id]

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
        """Persist everything pending, normally in one transaction.

        Returns the number of device statuses written. When the database cannot
        be used right now (locked, disk full, I/O error) everything is kept for
        the next attempt and the error is raised. Any other failure means some
        device's rows cannot be written: the batch is retried one device per
        transaction, and what still fails is dropped, so that one device cannot
        keep every other device's data out of the database.

        Flushes run one at a time: a second call waits for the first to finish
        (it is never skipped), so a newer snapshot cannot be committed before
        an older one that is still being written.
        """
        with self._flush_lock:
            return self._flush(session_factory)

    def _flush(self, session_factory: sessionmaker[Session]) -> int:
        """Caller holds _flush_lock."""
        with self._lock:
            batch = _Batch(
                devices={i: replace(d) for i, d in self._devices.items() if d.dirty},
                transitions=list(self._transitions),
                windows=self._windows,
                tokens=dict(self._token_last_used),
                forgotten=frozenset(self._forgotten),
            )
            self._windows = {}
            for device in self._devices.values():
                device.dirty = False
            self._token_last_used.clear()
            self._transitions.clear()
            dropped = (self._dropped_samples, self._dropped_transitions)
            self._dropped_samples = self._dropped_transitions = 0
        if any(dropped):
            log.warning(
                "flushes kept failing: dropped the oldest %d metric sample(s) and "
                "%d status change(s) held in memory",
                *dropped,
            )
        if batch.empty():
            return 0

        try:
            results = [_write(session_factory, batch)]
        except Exception as error:
            if _is_transient(error):
                self._put_back(batch)
                log.exception("failed to flush device state; kept for the next attempt")
                raise
            log.warning("flushing device state failed (%r); retrying device by device", error)
            results = []
            parts = batch.split()
            for n, part in enumerate(parts):
                try:
                    results.append(_write(session_factory, part))
                except Exception as part_error:
                    if _is_transient(part_error):
                        # Put back in one go, in the order they were taken:
                        # part by part, each would land in front of the last.
                        self._put_back(batch.subset(parts[n:]))
                        self._settle(results)
                        log.exception("failed to flush device state; kept for the next attempt")
                        raise
                    # Retrying would fail the same way on every flush.
                    log.error("dropped %s: it cannot be written", part.describe(), exc_info=True)
        self._settle(results)
        return sum(result.written for result in results)

    def _put_back(self, batch: "_Batch") -> None:
        """Keep what a failed flush took, in front of anything newer."""
        with self._lock:
            for device_id in batch.devices:
                live = self._devices.get(device_id)
                if live is not None:
                    live.dirty = True
            for token_id, used_at in batch.tokens.items():
                self._token_last_used.setdefault(token_id, used_at)
            self._transitions[:0] = [
                t for t in batch.transitions if t.device_id not in self._forgotten
            ]
            self._trim_transitions()
            for device_id, window in batch.windows.items():
                if device_id in self._forgotten:
                    continue
                newer = self._windows.setdefault(device_id, window)
                if newer is not window:
                    newer.merge_older(window)
                self._dropped_samples += newer.trim()

    def _settle(self, results: list["_Written"]) -> None:
        """Apply what the database said about devices that were or were not found."""
        with self._lock:
            for result in results:
                for device_id in result.gone:
                    # Deleted without forget() having run yet, or brought back
                    # into memory before it did.
                    self._forget(device_id)
                # The database gave a forgotten id to a new device.
                self._forgotten -= result.reused


@dataclass
class _Batch:
    """What one flush takes from the store."""

    devices: dict[int, LiveDevice] = field(default_factory=dict)
    transitions: list[Transition] = field(default_factory=list)
    windows: dict[int, MetricWindow] = field(default_factory=dict)
    tokens: dict[int, datetime] = field(default_factory=dict)
    forgotten: frozenset[int] = frozenset()

    def device_ids(self) -> set[int]:
        return {*self.devices, *self.windows, *(t.device_id for t in self.transitions)}

    def empty(self) -> bool:
        return not (self.device_ids() or self.tokens or self.forgotten)

    def split(self) -> list["_Batch"]:
        """One batch per device, then one for the rest."""
        parts = [
            _Batch(
                devices={i: self.devices[i]} if i in self.devices else {},
                transitions=[t for t in self.transitions if t.device_id == i],
                windows={i: self.windows[i]} if i in self.windows else {},
            )
            for i in sorted(self.device_ids())
        ]
        if self.tokens or self.forgotten:
            parts.append(_Batch(tokens=self.tokens, forgotten=self.forgotten))
        return parts

    def subset(self, parts: list["_Batch"]) -> "_Batch":
        """What `parts` (from split) hold, with the transitions in this batch's order."""
        ids = set().union(*(part.device_ids() for part in parts))
        rest = any(part.tokens or part.forgotten for part in parts)
        return _Batch(
            devices={i: d for i, d in self.devices.items() if i in ids},
            transitions=[t for t in self.transitions if t.device_id in ids],
            windows={i: w for i, w in self.windows.items() if i in ids},
            tokens=self.tokens if rest else {},
            forgotten=self.forgotten if rest else frozenset(),
        )

    def describe(self) -> str:
        ids = sorted(self.device_ids())
        if ids:
            return "pending state of device " + ", ".join(map(str, ids))
        return "pending token last-used times"


@dataclass
class _Written:
    written: int = 0
    # Devices that no longer exist.
    gone: set[int] = field(default_factory=set)
    # Forgotten ids that belong to a device again.
    reused: set[int] = field(default_factory=set)


def _write(session_factory: sessionmaker[Session], batch: _Batch) -> _Written:
    """Write one batch in one transaction. No store lock is held here."""
    result = _Written()
    with session_factory.begin() as session:
        if batch.forgotten:
            result.reused = set(
                session.scalars(select(Device.id).where(Device.id.in_(batch.forgotten)))
            )
        known = {i: session.get(Device, i) for i in batch.device_ids()}
        result.gone = {i for i, device in known.items() if device is None}
        for device_id, live in batch.devices.items():
            device = known[device_id]
            if device is None:  # deleted since the heartbeat arrived
                continue
            for name in ("hostname", "os_name", "os_version"):
                value = getattr(live, name)
                if value is not None and getattr(device, name) != value:
                    setattr(device, name, value)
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
            result.written += 1
        for transition in batch.transitions:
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
        for device_id, window in batch.windows.items():
            if known[device_id] is not None and window.samples:
                session.add(window.to_row(device_id))
        for token_id, used_at in batch.tokens.items():
            token = session.get(ApiToken, token_id)
            if token is not None:
                token.last_used_at = used_at
    return result


def _is_transient(error: Exception) -> bool:
    """Whether a failed write says the database is unavailable, not the data bad.

    SQLite reports a locked or busy database, a full disk and I/O errors as
    OperationalError. Constraint violations (a device deleted meanwhile), values
    SQLite cannot store (OverflowError) and anything else are about the rows.
    """
    if isinstance(error, sa_exc.DBAPIError) and error.connection_invalidated:
        return True
    return isinstance(
        error,
        (
            sa_exc.OperationalError,
            sa_exc.TimeoutError,  # no pooled connection free
            sa_exc.DisconnectionError,
            sqlite3.OperationalError,
            OSError,
            MemoryError,
        ),
    )


def _as_utc(value: datetime | str | None) -> datetime | None:
    # An aggregate bypasses the UTCDateTime column type, so SQLite hands back a
    # string or a naive datetime.
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
