"""In-memory device state with batched persistence (plan 4.4).

A heartbeat arrives every ~15 seconds per device. Writing each one to SQLite
would mean a microSD write per heartbeat, so heartbeats only update this store
and `flush()` persists every dirty device in a single transaction.
"""

import logging
import threading
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import ApiToken, Device, DeviceStatus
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
    dirty: bool = False


class StateStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._devices: dict[int, LiveDevice] = {}
        self._token_last_used: dict[int, datetime] = {}

    def load(self, session_factory: sessionmaker[Session]) -> None:
        """Restore the last persisted state after a restart."""
        with session_factory() as session:
            rows = session.scalars(select(DeviceStatus)).all()
        with self._lock:
            for row in rows:
                self._devices[row.device_id] = LiveDevice(
                    last_seen_at=row.last_seen_at,
                    agent_version=row.agent_version,
                    protocol_version=row.protocol_version,
                )

    def record_heartbeat(
        self, device_id: int, token_id: int, heartbeat: Heartbeat, received_at: datetime
    ) -> None:
        # received_at is the server clock: agent clocks are not trusted (plan 9.0).
        with self._lock:
            self._devices[device_id] = LiveDevice(
                last_seen_at=received_at,
                agent_version=heartbeat.agent_version,
                protocol_version=heartbeat.protocol_version,
                hostname=heartbeat.hostname,
                os_name=heartbeat.os_name,
                os_version=heartbeat.os_version,
                metrics=heartbeat.metrics,
                dirty=True,
            )
            self._token_last_used[token_id] = received_at

    def get(self, device_id: int) -> LiveDevice | None:
        with self._lock:
            live = self._devices.get(device_id)
            return replace(live) if live else None

    def flush(self, session_factory: sessionmaker[Session]) -> int:
        """Persist every dirty device in one transaction. Returns the count written."""
        with self._lock:
            pending = {i: replace(d) for i, d in self._devices.items() if d.dirty}
            tokens = dict(self._token_last_used)
            for device in self._devices.values():
                device.dirty = False
            self._token_last_used.clear()

        if not pending and not tokens:
            return 0

        try:
            with session_factory.begin() as session:
                for device_id, live in pending.items():
                    device = session.get(Device, device_id)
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
                    status.last_seen_at = live.last_seen_at
                    status.agent_status = "ok"
                    status.agent_version = live.agent_version
                    status.protocol_version = live.protocol_version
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
            log.exception("failed to flush device state to the database")
            raise
        return len(pending)
