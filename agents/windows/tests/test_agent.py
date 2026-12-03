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


def test_reporter_initialization_sets_up_the_client():
    # The helper above swaps the client out, so build one the way the agent does.
    reporter = Reporter("http://devicehub.test:8000/", "dh_secret", timeout_s=7)
    try:
        client = reporter._client
        assert str(client.base_url) == "http://devicehub.test:8000"
        assert client.headers["Authorization"] == "Bearer dh_secret"
        assert client.timeout == httpx.Timeout(7)
        assert client.follow_redirects is False
    finally:
        reporter.close()
    assert reporter._client.is_closed


def test_reporter_default_timeout_is_ten_seconds():
    reporter = Reporter("http://devicehub.test", "dh_secret")
    try:
        assert reporter._client.timeout == httpx.Timeout(10)
    finally:
        reporter.close()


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


# --- response handling -------------------------------------------------------


def _heartbeat():
    return Collector().build_heartbeat()


def test_non_json_200_is_a_retryable_report_error():
    reporter = _reporter_with(lambda request: httpx.Response(200, text="<html>proxy</html>"))
    with pytest.raises(ReportError) as excinfo:
        reporter.send(_heartbeat())
    assert not excinfo.value.fatal
    assert "unreadable response" in str(excinfo.value)


def test_wrong_schema_200_is_a_retryable_report_error():
    reporter = _reporter_with(
        lambda request: httpx.Response(200, json={"unexpected": ["x" * 5000]})
    )
    with pytest.raises(ReportError) as excinfo:
        reporter.send(_heartbeat())
    assert not excinfo.value.fatal
    assert len(str(excinfo.value)) < 400


@pytest.mark.parametrize(
    ("status_code", "fatal"),
    [(400, True), (401, True), (403, True), (422, True), (500, False), (502, False), (503, False)],
)
def test_status_classification(status_code, fatal):
    reporter = _reporter_with(lambda request: httpx.Response(status_code, text="nope"))
    with pytest.raises(ReportError) as excinfo:
        reporter.send(_heartbeat())
    assert excinfo.value.fatal is fatal


def test_422_reason_is_in_the_message_truncated_and_without_the_token():
    detail = '{"detail":[{"loc":["body","metrics"],"msg":"' + "y" * 2000 + '"}]}'
    reporter = _reporter_with(lambda request: httpx.Response(422, text=detail))
    with pytest.raises(ReportError) as excinfo:
        reporter.send(_heartbeat())
    message = str(excinfo.value)
    assert "422" in message and "metrics" in message
    assert len(message) < 450
    assert "dh_test" not in message and "Bearer" not in message


# --- backoff caps and the loop -----------------------------------------------


def _settings(**overrides):
    from devicehub_agent.config import AgentSettings

    return AgentSettings(_env_file=None, token="dh_test", **overrides)


def test_backoff_caps_depend_on_the_error_class():
    from devicehub_agent.main import backoff_delay

    settings = _settings()
    assert backoff_delay(settings, 0, False) == 15
    assert backoff_delay(settings, 20, False) == settings.network_max_backoff_s <= 45
    assert backoff_delay(settings, 20, True) == settings.max_backoff_s == 300
    assert backoff_delay(settings, 1, False) == 30


def test_existing_env_with_max_backoff_still_loads_and_never_undercuts_interval():
    from devicehub_agent.main import backoff_delay

    settings = _settings(max_backoff_s=60, interval_s=120)
    assert backoff_delay(settings, 5, False) == 120
    assert backoff_delay(settings, 5, True) == 120


class _StopLoop(BaseException):
    pass


def _run_loop(monkeypatch, send, iterations, build=None):
    """Run agent_main.run() with a fake reporter/collector; returns the sleeps."""
    from devicehub_agent import main as agent_main

    class FakeReporter:
        def __init__(self, *args):
            pass

        def send(self, heartbeat):
            return send()

        def close(self):
            pass

    class FakeCollector:
        def __init__(self, *args):
            pass

        def prime(self):
            pass

        def build_heartbeat(self):
            return build() if build else object()

    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > iterations:
            raise _StopLoop

    monkeypatch.setattr(agent_main, "Reporter", FakeReporter)
    monkeypatch.setattr(agent_main, "Collector", FakeCollector)
    monkeypatch.setattr(agent_main.time, "sleep", fake_sleep)
    with pytest.raises(_StopLoop):
        agent_main.run(_settings())
    return sleeps


def test_unexpected_exception_does_not_end_the_loop_and_is_logged(monkeypatch, caplog):
    calls = []

    def send():
        calls.append(1)
        raise RuntimeError("boom")

    with caplog.at_level("INFO", logger="devicehub_agent"):
        sleeps = _run_loop(monkeypatch, send, iterations=4)

    assert len(calls) == 4
    assert sleeps[-1] <= 40  # short cap
    errors = [r for r in caplog.records if r.exc_info]
    assert len(errors) == 4 and "boom" in caplog.text


def test_collection_error_does_not_end_the_loop(monkeypatch, caplog):
    def build():
        raise OSError("psutil failed")

    with caplog.at_level("INFO", logger="devicehub_agent"):
        sleeps = _run_loop(monkeypatch, lambda: None, iterations=3, build=build)

    assert len(sleeps) == 4
    assert "psutil failed" in caplog.text


def test_first_heartbeat_is_sent_without_waiting_an_interval(monkeypatch):
    events = []

    def send():
        events.append("send")

    def build():
        events.append("build")
        return object()

    from devicehub_agent import main as agent_main

    sleeps = _run_loop(monkeypatch, send, iterations=3, build=build)
    settings = _settings()
    # Only the short measuring window comes before the first heartbeat ...
    assert sleeps[0] == agent_main.FIRST_SAMPLE_WINDOW_S < settings.interval_s
    assert events[:2] == ["build", "send"]
    # ... and the interval separates the following ones while healthy.
    assert sleeps[1:] == [settings.interval_s] * (len(sleeps) - 1)


def test_backoff_after_a_failed_first_heartbeat_is_unchanged(monkeypatch):
    def send():
        raise ReportError("cannot reach server")

    sleeps = _run_loop(monkeypatch, send, iterations=4)
    from devicehub_agent.main import FIRST_SAMPLE_WINDOW_S

    assert sleeps == [FIRST_SAMPLE_WINDOW_S, 30, 40, 40, 40]


def test_first_heartbeat_after_the_window_is_valid():
    collector = Collector()
    collector.prime()
    heartbeat = collector.build_heartbeat()
    # The shared protocol accepts it (rates may be None, but here they are set).
    from devicehub_shared.protocol import Heartbeat

    Heartbeat.model_validate(heartbeat.model_dump())
    assert heartbeat.metrics.disks, "the first heartbeat carries the disks"


def test_loop_uses_the_long_cap_only_after_a_fatal_error(monkeypatch):
    def send():
        raise ReportError("rejected", fatal=True)

    sleeps = _run_loop(monkeypatch, send, iterations=12)
    assert max(sleeps) == 300

    def send_net():
        raise ReportError("cannot reach server")

    sleeps = _run_loop(monkeypatch, send_net, iterations=12)
    assert max(sleeps) == 40
