"""Collects the metrics a device reports about itself.

Platform neutral (psutil). One copy for both sides: the Windows agent sends the
result as a heartbeat, the server feeds it to its own state for the device it
runs on (plan 10.2). Imported explicitly, not from the package root, so code
that only needs the protocol does not load psutil.
"""

import logging
import platform
import socket
import time
from collections.abc import Callable
from datetime import UTC, datetime

import psutil

from devicehub_shared.protocol import PROTOCOL_VERSION, DiskUsage, Heartbeat, Metrics

log = logging.getLogger(__name__)

# Readings beyond psutil, as Metrics field names (e.g. cpu_temp_c). A value of
# None means "could not be read".
ExtraMetrics = Callable[[], dict[str, float | None]]

# Interfaces left out of the network rate, by lower-case name. Loopback is not
# network traffic. A tunnel or virtual adapter carries traffic that also
# crosses a physical adapter (Tailscale's packets leave through eth0 or Wi-Fi
# encrypted), so counting both would count it twice.
#   Linux (the Pi): lo, tailscale0, wg0, tun0, docker0, veth*, br-*, virbr0
#   Windows: "Loopback Pseudo-Interface 1", "Tailscale", "vEthernet (WSL)",
#            "OpenVPN TAP-Windows6", "ZeroTier One [...]", "VMware Network Adapter VMnet8"
_SKIPPED_PREFIXES = (
    "tailscale",
    "tun",
    "tap",
    "utun",
    "wg",
    "zt",
    "docker",
    "veth",
    "br-",
    "virbr",
    "cni",
    "flannel",
    "vethernet",
    "vmnet",
    "vboxnet",
)
_SKIPPED_PARTS = (
    "loopback",
    "tailscale",
    "wireguard",
    "zerotier",
    "openvpn",
    "tap-windows",
    "wintun",
    "vmware",
    "virtualbox",
    "hyper-v",
)


def counts_as_network(name: str) -> bool:
    """Whether an interface's traffic belongs in the device's network rate."""
    lowered = name.strip().lower()
    # lo, lo0; not "Local Area Connection", an ordinary Windows adapter.
    if lowered == "lo" or (lowered.startswith("lo") and lowered[2:].isdigit()):
        return False
    if lowered.startswith(_SKIPPED_PREFIXES):
        return False
    return not any(part in lowered for part in _SKIPPED_PARTS)


class Collector:
    """Builds heartbeats. Keeps the state that rates and the disk timer need."""

    def __init__(
        self,
        agent_version: str,
        disk_interval_s: float = 300,
        clock: Callable[[], float] = time.monotonic,
        extra_metrics: ExtraMetrics | None = None,
    ) -> None:
        self._agent_version = agent_version
        self._disk_interval_s = disk_interval_s
        self._clock = clock
        self._extra_metrics = extra_metrics
        # (when, {interface: (bytes received, bytes sent)}) of the last reading.
        self._net: tuple[float, dict[str, tuple[int, int]]] | None = None
        self._disks_sent_at: float | None = None

    def prime(self) -> None:
        """Start the CPU and network measurement windows.

        `cpu_percent(interval=None)` reports usage since the previous call, so the
        first call has nothing to compare against and returns a meaningless 0.0.
        """
        psutil.cpu_percent(interval=None)
        self._net_rates()
        if self._extra_metrics is not None:
            self._extra_metrics()

    def collect_metrics(self) -> Metrics:
        memory = psutil.virtual_memory()
        rx, tx = self._net_rates()
        extra = self._extra_metrics() if self._extra_metrics is not None else {}
        return Metrics(
            cpu_percent=min(100.0, max(0.0, psutil.cpu_percent(interval=None))),
            ram_used_bytes=memory.total - memory.available,
            ram_total_bytes=memory.total,
            net_rx_bps=rx,
            net_tx_bps=tx,
            disks=self._disks_if_due(),
            **extra,
        )

    def build_heartbeat(self, with_metrics: bool = True) -> Heartbeat:
        return Heartbeat(
            protocol_version=PROTOCOL_VERSION,
            agent_version=self._agent_version,
            hostname=socket.gethostname(),
            os_name=platform.system(),
            os_version=f"{platform.release()} ({platform.version()})",
            collected_at=datetime.now(UTC),
            metrics=self.collect_metrics() if with_metrics else None,
        )

    def _net_rates(self) -> tuple[float | None, float | None]:
        """Bytes per second received and sent since the previous call.

        Summed over the interfaces that count (`counts_as_network`), each
        compared with its own previous reading: an adapter that appears (a USB
        or VPN adapter plugged in) adds nothing until its second reading, and
        one that disappears simply drops out, instead of moving the total by
        its whole counter.
        """
        counters = {
            name: (c.bytes_recv, c.bytes_sent)
            for name, c in psutil.net_io_counters(pernic=True).items()
            if counts_as_network(name)
        }
        now = self._clock()
        previous, self._net = self._net, (now, counters)
        if previous is None:
            return None, None
        elapsed = now - previous[0]
        rx = tx = 0
        for name, (recv, sent) in counters.items():
            before = previous[1].get(name)
            if before is None:
                continue
            # Counters go backwards when an adapter is reset; skip that reading
            # rather than report a negative or huge rate.
            if recv < before[0] or sent < before[1]:
                return None, None
            rx += recv - before[0]
            tx += sent - before[1]
        if elapsed <= 0:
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
