"""Collects the metrics the agent is allowed to report."""

import logging
import platform
import socket
import time
from collections.abc import Callable
from datetime import UTC, datetime

import psutil

from devicehub_agent import __version__
from devicehub_shared import PROTOCOL_VERSION, DiskUsage, Heartbeat, Metrics

log = logging.getLogger(__name__)


class Collector:
    """Builds heartbeats. Keeps the state that rates and the disk timer need."""

    def __init__(
        self, disk_interval_s: float = 300, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._disk_interval_s = disk_interval_s
        self._clock = clock
        self._net: tuple[float, int, int] | None = None
        self._disks_sent_at: float | None = None

    def prime(self) -> None:
        """Start the CPU and network measurement windows.

        `cpu_percent(interval=None)` reports usage since the previous call, so the
        first call has nothing to compare against and returns a meaningless 0.0.
        """
        psutil.cpu_percent(interval=None)
        self._net_rates()

    def collect_metrics(self) -> Metrics:
        memory = psutil.virtual_memory()
        rx, tx = self._net_rates()
        return Metrics(
            cpu_percent=min(100.0, max(0.0, psutil.cpu_percent(interval=None))),
            ram_used_bytes=memory.total - memory.available,
            ram_total_bytes=memory.total,
            net_rx_bps=rx,
            net_tx_bps=tx,
            disks=self._disks_if_due(),
        )

    def build_heartbeat(self) -> Heartbeat:
        return Heartbeat(
            protocol_version=PROTOCOL_VERSION,
            agent_version=__version__,
            hostname=socket.gethostname(),
            os_name=platform.system(),
            os_version=f"{platform.release()} ({platform.version()})",
            collected_at=datetime.now(UTC),
            metrics=self.collect_metrics(),
        )

    def _net_rates(self) -> tuple[float | None, float | None]:
        """Bytes per second received and sent since the previous call."""
        counters = psutil.net_io_counters()
        now = self._clock()
        previous, self._net = self._net, (now, counters.bytes_recv, counters.bytes_sent)
        if previous is None:
            return None, None
        elapsed = now - previous[0]
        rx = counters.bytes_recv - previous[1]
        tx = counters.bytes_sent - previous[2]
        # Counters go backwards when an adapter is reset; skip that reading
        # rather than report a negative or huge rate.
        if elapsed <= 0 or rx < 0 or tx < 0:
            return None, None
        return rx / elapsed, tx / elapsed

    def _disks_if_due(self) -> list[DiskUsage] | None:
        now = self._clock()
        if self._disks_sent_at is not None and now - self._disks_sent_at < self._disk_interval_s:
            return None
        self._disks_sent_at = now
        return collect_disks()


def collect_disks() -> list[DiskUsage]:
    disks: list[DiskUsage] = []
    for part in psutil.disk_partitions(all=False):
        # Optical drives and card readers without media have no file system.
        if not part.fstype or "cdrom" in part.opts:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError as exc:
            log.debug("skipping %s: %s", part.mountpoint, exc)
            continue
        if usage.total > 0:
            disks.append(
                DiskUsage(mount=part.mountpoint, used_bytes=usage.used, total_bytes=usage.total)
            )
    return disks[:32]
