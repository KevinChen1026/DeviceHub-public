import httpx
import pytest

from devicehub_agent import __version__
from devicehub_agent.collector import Collector
from devicehub_agent.reporter import Reporter, ReportError, next_delay
from devicehub_shared import PROTOCOL_VERSION


def test_heartbeat_contains_sane_metrics():
    collector = Collector()
    collector.prime()
    heartbeat = collector.build_heartbeat()

    assert heartbeat.protocol_version == PROTOCOL_VERSION
    assert heartbeat.agent_version == __version__
    assert heartbeat.hostname
    assert heartbeat.collected_at.tzinfo is not None
    assert 0 <= heartbeat.metrics.cpu_percent <= 100
    assert 0 < heartbeat.metrics.ram_used_bytes <= heartbeat.metrics.ram_total_bytes
    # Primed, so the second network reading yields a rate.
    assert heartbeat.metrics.net_rx_bps is not None and heartbeat.metrics.net_rx_bps >= 0
    assert heartbeat.metrics.disks, "the system drive should be reported"
    assert all(0 <= d.used_bytes <= d.total_bytes for d in heartbeat.metrics.disks)


def test_delay_is_the_interval_while_healthy():
    assert next_delay(15, 0, 300) == 15


def test_delay_backs_off_exponentially_and_is_capped():
    assert next_delay(15, 1, 300) == 30
    assert next_delay(15, 2, 300) == 60
    assert next_delay(15, 10, 300) == 300
    assert next_delay(15, 10_000, 300) == 300


def _reporter_with(handler) -> Reporter:
    reporter = Reporter("http://devicehub.test", "dh_test")
    reporter._client = httpx.Client(
        base_url="http://devicehub.test", transport=httpx.MockTransport(handler)
    )
    return reporter


@pytest.mark.parametrize("status_code", [401, 403])
def test_rejected_token_is_reported_as_fatal(status_code):
    reporter = _reporter_with(lambda request: httpx.Response(status_code))
    with pytest.raises(ReportError) as excinfo:
        reporter.send(Collector().build_heartbeat())
    assert excinfo.value.fatal


def test_unreachable_server_is_retryable():
    def handler(request):
        raise httpx.ConnectError("connection refused")

    reporter = _reporter_with(handler)
    with pytest.raises(ReportError) as excinfo:
        reporter.send(Collector().build_heartbeat())
    assert not excinfo.value.fatal
