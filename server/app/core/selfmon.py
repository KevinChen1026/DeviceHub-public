"""The server monitoring the device it runs on (plan 10.2).

The Pi is the central server, so it gets no separate agent: this process
collects the same metrics an agent would, plus CPU temperature and the system
disk's write rate, and hands them to the StateStore as if a heartbeat had
arrived. Averaging, batched writes, rollups and retention then work as for any
other device.

Which device that is, is the one ticked 「這台是 DeviceHub 伺服器」 on the 設定
page. With none ticked, nothing is collected.
"""

import asyncio
import logging
import threading
from datetime import datetime

from sqlalchemy import select

from app import __version__
from app.core.sensors import ServerSensors
from app.core.timeutil import utcnow
from app.models import Device
from devicehub_shared.collector import Collector

log = logging.getLogger(__name__)


class SelfMonitor:
    def __init__(self, state, collector: Collector | None = None) -> None:
        self._state = state
        self._collector = collector or Collector(__version__, extra_metrics=ServerSensors())
        # The device the measurement windows were started for.
        self._primed_for: int | None = None
        # A tick runs in a worker thread, which cancelling the loop does not
        # stop; it may even start after the loop was cancelled. Shutdown calls
        # stop() before disposing the engine, so no tick opens a connection
        # afterwards and keeps the database file open (locked, on Windows).
        self._busy = threading.Lock()
        self._stopped = False

    def stop(self) -> None:
        """Wait for a running tick, and make every later tick do nothing."""
        with self._busy:
            self._stopped = True

    def _server_device_id(self) -> int | None:
        with self._state.session_factory() as session:
            return session.scalar(select(Device.id).where(Device.is_server, Device.enabled))

    def tick(self, now: datetime | None = None) -> int | None:
        """Collect once. Returns the device reported on, or None without one."""
        with self._busy:
            if self._stopped:
                return None
            return self._tick(now)

    def _tick(self, now: datetime | None) -> int | None:
        store = self._state.store
        # Before reading: should the box be unticked (or the device disabled)
        # while this collects, the report is dropped instead of stored.
        switches = store.switch_marks()
        device_id = self._server_device_id()
        if device_id is None:
            self._primed_for = None
            return None
        first = self._primed_for != device_id
        if first:
            # CPU usage and the rates compare against the previous reading. The
            # first report after start-up (or after the box was ticked) has none,
            # so it carries no metrics rather than made-up ones.
            self._collector.prime()
            self._primed_for = device_id
        report = self._collector.build_heartbeat(with_metrics=not first)
        if store.record_self_report(device_id, report, now or utcnow(), switches):
            # A status change is written right away (plan 4.4). If that fails the
            # store keeps it for the next flush.
            try:
                store.flush(self._state.session_factory)
            except Exception:
                log.warning("could not write the server's own status change yet")
        return device_id


async def self_monitor_loop(state) -> None:
    monitor = state.selfmon
    while True:
        try:
            await asyncio.to_thread(monitor.tick)
        except Exception:
            log.exception("collecting the server's own metrics failed")
        await asyncio.sleep(state.settings.self_interval_s)
