"""The agent's collector: the shared one, reporting this agent's version."""

import time
from collections.abc import Callable

from devicehub_agent import __version__
from devicehub_shared import collector as shared

collect_disks = shared.collect_disks


class Collector(shared.Collector):
    def __init__(
        self, disk_interval_s: float = 300, clock: Callable[[], float] = time.monotonic
    ) -> None:
        super().__init__(__version__, disk_interval_s, clock)
