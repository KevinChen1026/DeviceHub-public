"""Linux-only readings for the device the server runs on (plan 10.2).

CPU temperature comes from /sys/class/thermal, and the write rate of the system
disk from /proc/diskstats: that rate is how the microSD wear estimated in plan
4.4 gets measured. Anything that cannot be read is None, never 0, so a Windows
development machine simply reports neither.

Paths are parameters so the parsing can be tested anywhere with fixture files.
"""

import re
import time
from collections.abc import Callable
from pathlib import Path

THERMAL_ROOT = Path("/sys/class/thermal")
MOUNTINFO = Path("/proc/self/mountinfo")
DISKSTATS = Path("/proc/diskstats")

# Zone types that are the CPU: Raspberry Pi and other ARM boards, Intel.
CPU_ZONE_TYPES = ("cpu-thermal", "cpu_thermal", "x86_pkg_temp")

# /proc/diskstats always counts 512-byte sectors, whatever the device uses.
SECTOR_BYTES = 512

# mmcblk0p2 -> mmcblk0, nvme0n1p2 -> nvme0n1, sda2 -> sda.
_PARTITION = re.compile(r"^(?:(?P<numbered>(?:mmcblk|nvme\d+n|loop)\d+)p|(?P<lettered>[a-z]+))\d+$")


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return None


def _zone_temp(zone: Path) -> float | None:
    raw = _read(zone / "temp")
    try:
        celsius = int(raw.strip()) / 1000  # the kernel reports millidegrees
    except (AttributeError, ValueError):
        return None
    # A sensor that is not wired up reads as a nonsense value.
    return celsius if -50 <= celsius <= 200 else None


def read_cpu_temp_c(root: Path = THERMAL_ROOT) -> float | None:
    """CPU temperature in °C: the CPU's own zone, else the first readable one."""
    try:
        zones = sorted(root.glob("thermal_zone*"))
    except OSError:
        return None
    fallback = None
    for zone in zones:
        temp = _zone_temp(zone)
        if temp is None:
            continue
        if (_read(zone / "type") or "").strip() in CPU_ZONE_TYPES:
            return temp
        if fallback is None:
            fallback = temp
    return fallback


def root_device_number(mountinfo: Path = MOUNTINFO) -> tuple[int, int] | None:
    """(major, minor) of the block device mounted at /."""
    text = _read(mountinfo)
    if text is None:
        return None
    found = None
    for line in text.splitlines():
        # "36 1 179:2 / / rw,noatime shared:1 - ext4 /dev/mmcblk0p2 rw"
        fields = line.split()
        if len(fields) < 5 or fields[4] != "/":
            continue
        major, _, minor = fields[2].partition(":")
        if major.isdigit() and minor.isdigit():
            # A later mount at / covers an earlier one (the initramfs root).
            found = int(major), int(minor)
    return found


def _whole_disk(name: str, known: dict[str, int]) -> str:
    """The disk a partition is on, when diskstats lists it; else the name itself."""
    match = _PARTITION.match(name)
    if match:
        disk = match["numbered"] or match["lettered"]
        if disk in known:
            return disk
    return name


def read_sectors_written(
    mountinfo: Path = MOUNTINFO, diskstats: Path = DISKSTATS
) -> tuple[str, int] | None:
    """(device name, sectors written since boot) of the disk that holds /.

    The whole disk rather than the root partition, so writes to the other
    partitions of the same card (the boot partition) count too.
    """
    number = root_device_number(mountinfo)
    text = _read(diskstats)
    if number is None or text is None:
        return None
    written: dict[str, int] = {}
    root_name = None
    for line in text.splitlines():
        # major minor name reads merged sectors ms writes merged SECTORS ...
        fields = line.split()
        if len(fields) < 10 or not fields[9].isdigit():
            continue
        written[fields[2]] = int(fields[9])
        if fields[0].isdigit() and fields[1].isdigit():
            if (int(fields[0]), int(fields[1])) == number:
                root_name = fields[2]
    if root_name is None:
        # Not a plain block device (overlay, btrfs subvolume, network root).
        return None
    name = _whole_disk(root_name, written)
    return name, written[name]


class DiskWriteMeter:
    """Bytes per second written to the system disk since the previous reading."""

    def __init__(
        self,
        mountinfo: Path = MOUNTINFO,
        diskstats: Path = DISKSTATS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._mountinfo = mountinfo
        self._diskstats = diskstats
        self._clock = clock
        self._previous: tuple[float, str, int] | None = None

    def read(self) -> float | None:
        reading = read_sectors_written(self._mountinfo, self._diskstats)
        now = self._clock()
        if reading is None:
            self._previous = None
            return None
        previous, self._previous = self._previous, (now, *reading)
        if previous is None or previous[1] != reading[0]:
            return None  # a rate needs two readings of the same disk
        elapsed = now - previous[0]
        sectors = reading[1] - previous[2]
        # The counter restarts when the disk is re-attached; skip that reading
        # rather than report a negative or huge rate.
        if elapsed <= 0 or sectors < 0:
            return None
        return sectors * SECTOR_BYTES / elapsed


class ServerSensors:
    """The readings only the server reports, as Metrics fields."""

    def __init__(
        self,
        thermal_root: Path = THERMAL_ROOT,
        mountinfo: Path = MOUNTINFO,
        diskstats: Path = DISKSTATS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._thermal_root = thermal_root
        self._disk = DiskWriteMeter(mountinfo, diskstats, clock)

    def __call__(self) -> dict[str, float | None]:
        return {
            "cpu_temp_c": read_cpu_temp_c(self._thermal_root),
            "disk_write_bps": self._disk.read(),
        }
