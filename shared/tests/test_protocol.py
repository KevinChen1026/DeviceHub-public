import math

import pytest
from pydantic import ValidationError

from devicehub_shared import DiskUsage, Metrics
from devicehub_shared.protocol import MAX_BYTES, MAX_RATE_BPS

TiB = 1024**4
SQLITE_INTEGER_MAX = 2**63 - 1


def test_bounds_fit_in_a_sqlite_integer():
    assert MAX_BYTES <= SQLITE_INTEGER_MAX
    # Averaging a window of samples cannot push a value past it either.
    assert round(math.fsum([MAX_BYTES] * 240) / 240) <= SQLITE_INTEGER_MAX


def test_large_but_real_machines_are_accepted():
    Metrics(
        cpu_percent=100,
        ram_used_bytes=6 * TiB,
        ram_total_bytes=24 * TiB,
        net_rx_bps=400e9 / 8,  # a 400 Gbit/s link, saturated
        net_tx_bps=0.0,
        cpu_temp_c=-40.0,
        disk_write_bps=14e9,
        disks=[DiskUsage(mount="/pool", used_bytes=900 * TiB, total_bytes=1024 * TiB)],
    )


@pytest.mark.parametrize(
    "field, value",
    [
        ("ram_used_bytes", 2**70),
        ("ram_total_bytes", 2**63),
        ("cpu_percent", math.nan),
        ("cpu_percent", math.inf),
        ("net_rx_bps", math.inf),
        ("net_tx_bps", math.nan),
        ("cpu_temp_c", -math.inf),
        ("disk_write_bps", MAX_RATE_BPS * 2),
    ],
)
def test_values_sqlite_cannot_store_are_rejected(field, value):
    data = {"cpu_percent": 1.0, "ram_used_bytes": 1, "ram_total_bytes": 2, field: value}
    with pytest.raises(ValidationError) as caught:
        Metrics(**data)
    (error,) = caught.value.errors()
    assert error["loc"] == (field,)
    # The error stays printable as JSON (FastAPI echoes the input in a 422).
    assert not (isinstance(error["input"], float) and not math.isfinite(error["input"]))


def test_disk_sizes_are_bounded():
    with pytest.raises(ValidationError):
        DiskUsage(mount="C:\\", used_bytes=0, total_bytes=MAX_BYTES + 1)
