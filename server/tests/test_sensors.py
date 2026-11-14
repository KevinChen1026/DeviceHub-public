"""CPU temperature and system-disk write rate, parsed from fixture files.

The real files only exist on Linux; these tests run anywhere.
"""

from pathlib import Path

from app.core.sensors import (
    DiskWriteMeter,
    ServerSensors,
    read_cpu_temp_c,
    read_sectors_written,
    root_device_number,
)

# A Raspberry Pi 5 booted from microSD.
PI_MOUNTINFO = """\
22 27 0:21 / /sys rw,nosuid,nodev,noexec,relatime shared:7 - sysfs sysfs rw
23 27 0:22 / /proc rw,relatime shared:12 - proc proc rw
27 1 179:2 / / rw,noatime shared:1 - ext4 /dev/mmcblk0p2 rw
35 27 179:1 / /boot/firmware rw,relatime shared:30 - vfat /dev/mmcblk0p1 rw,fmask=0022
"""


def _diskstats(disk: int, boot: int, root: int) -> str:
    return (
        f" 179       0 mmcblk0 9000 2000 600000 4000 5000 3000 {disk} 9000 0 7000 13000\n"
        f" 179       1 mmcblk0p1 300 10 20000 100 5 0 {boot} 10 0 100 110\n"
        f" 179       2 mmcblk0p2 8600 1990 579000 3900 4995 3000 {root} 8990 0 6900 12890\n"
        "   1       0 ram0 0 0 0 0 0 0 0 0 0 0 0\n"
    )


def _zone(root: Path, index: int, kind: str | None, temp: str | None) -> None:
    zone = root / f"thermal_zone{index}"
    zone.mkdir(parents=True)
    if kind is not None:
        (zone / "type").write_text(kind + "\n")
    if temp is not None:
        (zone / "temp").write_text(temp + "\n")


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# ---------- temperature ----------


def test_temperature_is_millidegrees_of_the_cpu_zone(tmp_path):
    _zone(tmp_path, 0, "cpu-thermal", "48312")
    assert read_cpu_temp_c(tmp_path) == 48.312


def test_the_cpu_zone_wins_over_zones_listed_before_it(tmp_path):
    _zone(tmp_path, 0, "acpitz", "27800")
    _zone(tmp_path, 1, "x86_pkg_temp", "61000")
    assert read_cpu_temp_c(tmp_path) == 61.0


def test_without_a_cpu_zone_the_first_readable_one_is_used(tmp_path):
    _zone(tmp_path, 0, "acpitz", None)  # no temp file
    _zone(tmp_path, 1, "soc-thermal", "39500")
    _zone(tmp_path, 2, "gpu-thermal", "45000")
    assert read_cpu_temp_c(tmp_path) == 39.5


def test_no_temperature_is_none_not_zero(tmp_path):
    assert read_cpu_temp_c(tmp_path / "missing") is None  # e.g. Windows
    assert read_cpu_temp_c(tmp_path) is None  # no zones
    _zone(tmp_path, 0, "cpu-thermal", "garbage")
    assert read_cpu_temp_c(tmp_path) is None
    (tmp_path / "thermal_zone0" / "temp").write_text("-274000\n")  # sensor not wired
    assert read_cpu_temp_c(tmp_path) is None


# ---------- disk writes ----------


def _files(tmp_path, mountinfo: str | None = PI_MOUNTINFO, diskstats: str | None = None):
    mounts, stats = tmp_path / "mountinfo", tmp_path / "diskstats"
    if mountinfo is not None:
        mounts.write_text(mountinfo)
    if diskstats is not None:
        stats.write_text(diskstats)
    return mounts, stats


def test_root_is_found_by_its_device_number(tmp_path):
    mounts, _ = _files(tmp_path)
    assert root_device_number(mounts) == (179, 2)


def test_writes_are_counted_on_the_whole_disk_holding_root(tmp_path):
    mounts, stats = _files(tmp_path, diskstats=_diskstats(disk=800_000, boot=40, root=799_960))
    # mmcblk0, not mmcblk0p2: the boot partition wears the same card.
    assert read_sectors_written(mounts, stats) == ("mmcblk0", 800_000)


def test_a_root_that_is_a_whole_disk_or_unlisted_parent_is_used_as_is(tmp_path):
    mountinfo = "27 1 8:2 / / rw - ext4 /dev/sda2 rw\n"
    diskstats = "   8       2 sda2 10 0 100 5 20 0 4096 9 0 30 14\n"
    mounts, stats = _files(tmp_path, mountinfo, diskstats)
    assert read_sectors_written(mounts, stats) == ("sda2", 4096)

    stats.write_text("   8       0 sda 10 0 100 5 20 0 5000 9 0 30 14\n" + diskstats)
    assert read_sectors_written(mounts, stats) == ("sda", 5000)

    nvme = "27 1 259:2 / / rw - ext4 /dev/nvme0n1p2 rw\n"
    mounts.write_text(nvme)
    stats.write_text(
        " 259       0 nvme0n1 10 0 100 5 20 0 7000 9 0 30 14\n"
        " 259       2 nvme0n1p2 10 0 100 5 20 0 6000 9 0 30 14\n"
    )
    assert read_sectors_written(mounts, stats) == ("nvme0n1", 7000)


def test_write_rate_is_bytes_per_second(tmp_path):
    mounts, stats = _files(tmp_path, diskstats=_diskstats(800_000, 40, 799_960))
    clock = _Clock()
    meter = DiskWriteMeter(mounts, stats, clock)

    assert meter.read() is None  # a rate needs two readings

    clock.now = 15
    stats.write_text(_diskstats(800_300, 40, 800_260))
    assert meter.read() == 300 * 512 / 15

    clock.now = 30  # nothing written: a real zero, not "unknown"
    assert meter.read() == 0


def test_a_counter_that_went_backwards_is_skipped(tmp_path):
    mounts, stats = _files(tmp_path, diskstats=_diskstats(800_000, 40, 799_960))
    clock = _Clock()
    meter = DiskWriteMeter(mounts, stats, clock)
    meter.read()

    clock.now = 15
    stats.write_text(_diskstats(120, 0, 120))  # disk re-attached, counters restarted
    assert meter.read() is None

    clock.now = 25
    stats.write_text(_diskstats(1_120, 0, 1_120))
    assert meter.read() == 1_000 * 512 / 10


def test_unreadable_files_give_none_and_reading_recovers(tmp_path):
    mounts, stats = _files(tmp_path)  # no diskstats yet
    clock = _Clock()
    meter = DiskWriteMeter(mounts, stats, clock)
    assert meter.read() is None
    assert DiskWriteMeter(tmp_path / "nope", tmp_path / "nope2", clock).read() is None

    stats.write_text(_diskstats(1_000, 0, 1_000))
    assert meter.read() is None  # first real reading
    clock.now = 10
    stats.write_text(_diskstats(1_200, 0, 1_200))
    assert meter.read() == 200 * 512 / 10


def test_a_root_without_a_block_device_has_no_rate(tmp_path):
    # overlay / btrfs roots have major 0 and no line in diskstats.
    mounts, stats = _files(
        tmp_path, "27 1 0:25 / / rw - overlay overlay rw\n", _diskstats(1_000, 0, 1_000)
    )
    meter = DiskWriteMeter(mounts, stats, _Clock())
    assert meter.read() is None
    assert meter.read() is None


def test_sensors_report_metrics_fields(tmp_path):
    _zone(tmp_path / "thermal", 0, "cpu-thermal", "50000")
    mounts, stats = _files(tmp_path, diskstats=_diskstats(1_000, 0, 1_000))
    clock = _Clock()
    sensors = ServerSensors(tmp_path / "thermal", mounts, stats, clock)

    assert sensors() == {"cpu_temp_c": 50.0, "disk_write_bps": None}
    clock.now = 10
    stats.write_text(_diskstats(1_100, 0, 1_100))
    assert sensors() == {"cpu_temp_c": 50.0, "disk_write_bps": 5120.0}


def test_sensors_on_a_machine_without_them_report_none(tmp_path):
    missing = tmp_path / "missing"
    assert ServerSensors(missing, missing, missing)() == {
        "cpu_temp_c": None,
        "disk_write_bps": None,
    }
