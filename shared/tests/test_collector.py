from types import SimpleNamespace

import pytest

from devicehub_shared import PROTOCOL_VERSION, Heartbeat, Metrics
from devicehub_shared import collector as collector_module
from devicehub_shared.collector import Collector


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_heartbeat_contains_sane_metrics():
    collector = Collector("9.9.9")
    collector.prime()
    heartbeat = collector.build_heartbeat()

    assert heartbeat.protocol_version == PROTOCOL_VERSION
    assert heartbeat.agent_version == "9.9.9"
    assert heartbeat.hostname
    assert heartbeat.collected_at.tzinfo is not None
    assert 0 <= heartbeat.metrics.cpu_percent <= 100
    assert 0 < heartbeat.metrics.ram_used_bytes <= heartbeat.metrics.ram_total_bytes
    # Primed, so the second network reading yields a rate.
    assert heartbeat.metrics.net_rx_bps is not None and heartbeat.metrics.net_rx_bps >= 0
    assert heartbeat.metrics.disks, "the system drive should be reported"
    assert all(0 <= d.used_bytes <= d.total_bytes for d in heartbeat.metrics.disks)
    # Nothing reads these unless the caller supplies a reader.
    assert heartbeat.metrics.cpu_temp_c is None
    assert heartbeat.metrics.disk_write_bps is None


def _fake_counters(monkeypatch, readings):
    """psutil.net_io_counters fed from a list of {interface: (recv, sent)}."""
    readings = iter(readings)

    def fake(pernic=False):
        per = {
            name: SimpleNamespace(bytes_recv=recv, bytes_sent=sent)
            for name, (recv, sent) in next(readings).items()
        }
        if pernic:
            return per
        return SimpleNamespace(
            bytes_recv=sum(c.bytes_recv for c in per.values()),
            bytes_sent=sum(c.bytes_sent for c in per.values()),
        )

    monkeypatch.setattr(collector_module.psutil, "net_io_counters", fake)


def test_network_rate_is_bytes_per_second_and_skips_counter_resets(monkeypatch):
    _fake_counters(
        monkeypatch,
        [{"eth0": r} for r in [(1_000, 500), (4_000, 1_500), (100, 50), (1_100, 250)]],
    )
    clock = _FakeClock()
    collector = Collector("1.0.0", clock=clock)

    assert collector._net_rates() == (None, None)
    clock.now = 10
    assert collector._net_rates() == (300, 100)
    clock.now = 20
    assert collector._net_rates() == (None, None)  # counters went backwards
    clock.now = 25
    assert collector._net_rates() == (200, 40)


def test_network_rate_leaves_out_loopback_and_tunnels(monkeypatch):
    def reading(n: int) -> dict:
        return {
            "eth0": (1_000 * n, 100 * n),
            "lo": (50_000 * n, 50_000 * n),
            # What went through the tunnel also went through eth0.
            "tailscale0": (700 * n, 70 * n),
            "Loopback Pseudo-Interface 1": (9_000 * n, 9_000 * n),
            "Tailscale": (700 * n, 70 * n),
            "vEthernet (WSL)": (300 * n, 30 * n),
            "Wi-Fi": (10 * n, 1 * n),
        }

    _fake_counters(monkeypatch, [reading(1), reading(2)])
    clock = _FakeClock()
    collector = Collector("1.0.0", clock=clock)
    assert collector._net_rates() == (None, None)
    clock.now = 1
    assert collector._net_rates() == (1_010, 101)


def test_an_adapter_that_appears_or_goes_does_not_move_the_rate(monkeypatch):
    _fake_counters(
        monkeypatch,
        [
            {"eth0": (1_000, 100)},
            {"eth0": (2_000, 200), "eth1": (9_999_999, 9_999_999)},  # plugged in
            {"eth0": (3_000, 300), "eth1": (10_000_999, 10_000_099)},
            {"eth0": (4_000, 400)},  # unplugged
        ],
    )
    clock = _FakeClock()
    collector = Collector("1.0.0", clock=clock)
    collector._net_rates()
    for expected in [(1_000, 100), (2_000, 200), (1_000, 100)]:
        clock.now += 1
        assert collector._net_rates() == expected


@pytest.mark.parametrize(
    ("name", "counted"),
    [
        ("eth0", True),
        ("wlan0", True),
        ("Ethernet", True),
        ("Wi-Fi", True),
        ("Local Area Connection", True),
        ("lo", False),
        ("lo0", False),
        ("Loopback Pseudo-Interface 1", False),
        ("tailscale0", False),
        ("Tailscale", False),
        ("wg0", False),
        ("tun0", False),
        ("docker0", False),
        ("veth1a2b3c", False),
        ("br-0123abcd", False),
        ("vEthernet (Default Switch)", False),
        ("OpenVPN TAP-Windows6", False),
        ("ZeroTier One [8056c2e21c000001]", False),
    ],
)
def test_which_interfaces_count_as_network(name, counted):
    assert collector_module.counts_as_network(name) is counted


def test_disks_are_sent_only_every_disk_interval(monkeypatch):
    monkeypatch.setattr(collector_module, "collect_disks", lambda: [])
    clock = _FakeClock()
    collector = Collector("1.0.0", disk_interval_s=300, clock=clock)

    assert collector._disks_if_due() == []
    clock.now = 299
    assert collector._disks_if_due() is None
    clock.now = 300
    assert collector._disks_if_due() == []


def test_extra_readings_are_merged_and_primed():
    calls = []

    def extra():
        calls.append(1)
        return {"cpu_temp_c": 48.5, "disk_write_bps": None}

    collector = Collector("1.0.0", extra_metrics=extra)
    collector.prime()
    assert len(calls) == 1  # rate readers need a first reading too

    metrics = collector.collect_metrics()
    assert metrics.cpu_temp_c == 48.5
    assert metrics.disk_write_bps is None


def test_a_heartbeat_without_metrics_reads_nothing():
    collector = Collector("1.0.0", extra_metrics=lambda: 1 / 0)
    assert collector.build_heartbeat(with_metrics=False).metrics is None


def test_payloads_without_the_new_fields_stay_valid():
    # What a 0.4.x agent sends: no cpu_temp_c, no disk_write_bps.
    old = {
        "protocol_version": PROTOCOL_VERSION,
        "agent_version": "0.4.1",
        "hostname": "KEVIN-PC",
        "os_name": "Windows",
        "os_version": "11",
        "collected_at": "2026-11-14T00:00:00Z",
        "metrics": {
            "cpu_percent": 12.5,
            "ram_used_bytes": 4 * 1024**3,
            "ram_total_bytes": 16 * 1024**3,
            "net_rx_bps": 10.0,
            "net_tx_bps": 5.0,
        },
    }
    heartbeat = Heartbeat.model_validate(old)
    assert heartbeat.metrics.cpu_temp_c is None
    assert heartbeat.metrics.disk_write_bps is None

    new = Metrics.model_validate({**old["metrics"], "cpu_temp_c": 51.2, "disk_write_bps": 2048})
    assert (new.cpu_temp_c, new.disk_write_bps) == (51.2, 2048)
