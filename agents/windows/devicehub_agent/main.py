"""Agent entry point: `uv run devicehub-agent`."""

import logging
import sys
import time

from devicehub_agent import __version__, collector
from devicehub_agent.config import AgentSettings
from devicehub_agent.reporter import Reporter, ReportError, next_delay

log = logging.getLogger("devicehub_agent")


def run(settings: AgentSettings) -> None:
    reporter = Reporter(settings.server_url, settings.token, settings.request_timeout_s)
    collector.prime()
    failures = 0
    log.info(
        "agent %s reporting to %s every %ss", __version__, settings.server_url, settings.interval_s
    )
    try:
        while True:
            time.sleep(next_delay(settings.interval_s, failures, settings.max_backoff_s))
            try:
                reporter.send(collector.build_heartbeat())
            except ReportError as exc:
                failures += 1
                # Fatal errors keep retrying too (slowly): the token may be
                # reissued on the server while the agent keeps running.
                level = logging.ERROR if exc.fatal else logging.WARNING
                retry_in = next_delay(settings.interval_s, failures, settings.max_backoff_s)
                log.log(level, "%s (failure #%d, retry in %.0fs)", exc, failures, retry_in)
            else:
                if failures:
                    log.info("connection restored after %d failed attempt(s)", failures)
                failures = 0
    finally:
        reporter.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = AgentSettings()
    if not settings.token:
        log.error("DEVICEHUB_AGENT_TOKEN is not set; see agents/windows/.env.example")
        return 2
    try:
        run(settings)
    except KeyboardInterrupt:
        log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
