from types import SimpleNamespace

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


def test_network_rate_is_bytes_per_second_and_skips_counter_resets(monkeypatch):
    readings = iter([(1_000, 500), (4_000, 1_500), (100, 50), (1_100, 250)])

    def fake_counters():
        recv, sent = next(readings)
        return SimpleNamespace(bytes_recv=recv, bytes_sent=sent)

    monkeypatch.setattr(collector_module.psutil, "net_io_counters", fake_counters)
    clock = _FakeClock()
    collector = Collector("1.0.0", clock=clock)

    assert collector._net_rates() == (None, None)
    clock.now = 10
    assert collector._net_rates() == (300, 100)
    clock.now = 20
    assert collector._net_rates() == (None, None)  # counters went backwards
    clock.now = 25
    assert collector._net_rates() == (200, 40)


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
