"""Agent entry point.

Development:  uv run devicehub-agent
Installed:    python -m devicehub_agent --env-file <agent.env> --log-file <agent.log>
              (started at boot as SYSTEM by the scheduled task the installer in
              deploy/windows/setup creates; install-agent.ps1 is deprecated)
"""

import argparse
import logging
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from devicehub_agent import __version__
from devicehub_agent.collector import Collector
from devicehub_agent.config import AgentSettings, load_settings, resolve_env_file
from devicehub_agent.reporter import Reporter, ReportError, next_delay

log = logging.getLogger("devicehub_agent")

LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUP_COUNT = 5

# The first heartbeat goes out this long after start, not a whole interval
# later. CPU usage and network rates are measured over the window that
# prime() opens: sent at once, CPU would be measured over a few milliseconds
# (psutil then reports 0.0 or a spike) and the rates would be noise.
FIRST_SAMPLE_WINDOW_S = 2.0


def run(settings: AgentSettings) -> None:
    reporter = Reporter(settings.server_url, settings.token, settings.request_timeout_s)
    collector = Collector(settings.disk_interval_s)
    collector.prime()
    failures = 0
    last_fatal = False
    log.info(
        "agent %s reporting to %s every %ss", __version__, settings.server_url, settings.interval_s
    )
    try:
        time.sleep(min(FIRST_SAMPLE_WINDOW_S, settings.interval_s))
        while True:
            try:
                reporter.send(collector.build_heartbeat())
            except ReportError as exc:
                failures += 1
                last_fatal = exc.fatal
                # Fatal errors keep retrying too (slowly): the token may be
                # reissued on the server while the agent keeps running.
                level = logging.ERROR if exc.fatal else logging.WARNING
                retry_in = backoff_delay(settings, failures, last_fatal)
                log.log(level, "%s (failure #%d, retry in %.0fs)", exc, failures, retry_in)
            except Exception:  # last resort: one bad iteration must not end the agent
                failures += 1
                last_fatal = False
                retry_in = backoff_delay(settings, failures, last_fatal)
                log.exception(
                    "unexpected error in the heartbeat loop (failure #%d, retry in %.0fs)",
                    failures,
                    retry_in,
                )
            else:
                if failures:
                    log.info("connection restored after %d failed attempt(s)", failures)
                failures = 0
                last_fatal = False
            time.sleep(backoff_delay(settings, failures, last_fatal))
    finally:
        reporter.close()


def backoff_delay(settings: AgentSettings, failures: int, fatal: bool) -> float:
    """Delay before the next attempt. Network-type failures use the short cap,
    errors that need a human (token or payload rejected) the long one."""
    cap = settings.max_backoff_s if fatal else settings.network_max_backoff_s
    # Never wait less than the normal interval, whatever the caps are set to.
    return next_delay(settings.interval_s, failures, max(cap, settings.interval_s))


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="devicehub-agent", description="DeviceHub agent")
    parser.add_argument("--env-file", help="settings file (default: agents/windows/.env)")
    parser.add_argument("--log-file", help="also write a rotating log to this file")
    return parser.parse_args(argv)


def setup_logging(log_file: str | None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8"
            )
        )
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, handlers=handlers, force=True)
    # httpx logs every request at INFO: one line per heartbeat (~5,700 a day) would
    # push useful history out of the rotated log. Failures are logged by run().
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging(args.log_file)

    try:
        return _main(args)
    except KeyboardInterrupt:
        log.info("stopped")
        return 0
    except Exception:
        # Without this the traceback goes to a stderr nobody reads.
        log.exception("agent stopped by a fatal error")
        return 1


def _main(args: argparse.Namespace) -> int:
    env_file = resolve_env_file(args.env_file)
    if args.env_file and not env_file.is_file():
        # An explicit path that does not exist is a broken install, not "use defaults".
        log.error("settings file not found: %s", env_file)
        return 2
    log.info("settings file: %s", env_file if env_file.is_file() else "(none, environment only)")

    settings = load_settings(env_file)
    if not settings.token:
        log.error("DEVICEHUB_AGENT_TOKEN is not set (settings file: %s)", env_file)
        return 2
    run(settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
