"""Collects the metrics the agent is allowed to report."""

import platform
import socket
from datetime import UTC, datetime

import psutil

from devicehub_agent import __version__
from devicehub_shared import PROTOCOL_VERSION, Heartbeat, Metrics


def prime() -> None:
    """Start the CPU measurement window.

    `cpu_percent(interval=None)` reports usage since the previous call, so the
    first call has nothing to compare against and returns a meaningless 0.0.
    """
    psutil.cpu_percent(interval=None)


def collect_metrics() -> Metrics:
    memory = psutil.virtual_memory()
    return Metrics(
        cpu_percent=min(100.0, max(0.0, psutil.cpu_percent(interval=None))),
        ram_used_bytes=memory.total - memory.available,
        ram_total_bytes=memory.total,
    )


def build_heartbeat() -> Heartbeat:
    return Heartbeat(
        protocol_version=PROTOCOL_VERSION,
        agent_version=__version__,
        hostname=socket.gethostname(),
        os_name=platform.system(),
        os_version=f"{platform.release()} ({platform.version()})",
        collected_at=datetime.now(UTC),
        metrics=collect_metrics(),
    )
