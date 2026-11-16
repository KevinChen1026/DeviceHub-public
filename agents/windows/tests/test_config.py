import logging

import pytest

from devicehub_agent import main as agent_main
from devicehub_agent.config import DEV_ENV_FILE, ENV_FILE_VAR, load_settings, resolve_env_file


def test_cli_env_file_wins_over_environment(tmp_path):
    cli = tmp_path / "cli.env"
    assert resolve_env_file(str(cli), {ENV_FILE_VAR: str(tmp_path / "var.env")}) == cli


def test_environment_variable_is_used_without_cli_value(tmp_path):
    var = tmp_path / "var.env"
    assert resolve_env_file(None, {ENV_FILE_VAR: str(var)}) == var


def test_falls_back_to_the_development_env_file():
    assert resolve_env_file(None, {}) == DEV_ENV_FILE


def test_settings_are_read_from_the_given_file(tmp_path, monkeypatch):
    for name in ("SERVER_URL", "TOKEN", "INTERVAL_S"):
        monkeypatch.delenv(f"DEVICEHUB_AGENT_{name}", raising=False)
    env_file = tmp_path / "agent.env"
    env_file.write_text(
        "# written by the installer\n"
        "DEVICEHUB_AGENT_SERVER_URL=https://pi.example.ts.net\r\n"
        "DEVICEHUB_AGENT_TOKEN=dh_secret\r\n"
        "DEVICEHUB_AGENT_INTERVAL_S=20\r\n",
        encoding="utf-8",
    )

    settings = load_settings(env_file)

    assert settings.server_url == "https://pi.example.ts.net"
    assert settings.token == "dh_secret"
    assert settings.interval_s == 20


@pytest.fixture
def restore_logging():
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


def test_missing_explicit_env_file_fails_and_is_logged(tmp_path, restore_logging):
    log_file = tmp_path / "logs" / "agent.log"

    code = agent_main.main(
        ["--env-file", str(tmp_path / "missing.env"), "--log-file", str(log_file)]
    )

    assert code == 2
    assert "settings file not found" in log_file.read_text(encoding="utf-8")


def test_per_request_http_logging_is_silenced(restore_logging):
    agent_main.setup_logging(None)

    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert logging.getLogger("devicehub_agent").isEnabledFor(logging.INFO)


def test_missing_token_fails(tmp_path, monkeypatch, restore_logging):
    monkeypatch.delenv("DEVICEHUB_AGENT_TOKEN", raising=False)
    env_file = tmp_path / "agent.env"
    env_file.write_text("DEVICEHUB_AGENT_SERVER_URL=https://pi.example.ts.net\n", encoding="utf-8")

    assert agent_main.main(["--env-file", str(env_file)]) == 2


def test_run_starts_with_settings_from_the_file(tmp_path, monkeypatch, restore_logging):
    monkeypatch.delenv("DEVICEHUB_AGENT_TOKEN", raising=False)
    env_file = tmp_path / "agent.env"
    env_file.write_text("DEVICEHUB_AGENT_TOKEN=dh_secret\n", encoding="utf-8")
    seen = {}
    monkeypatch.setattr(
        agent_main, "run", lambda settings: seen.setdefault("token", settings.token)
    )

    assert agent_main.main(["--env-file", str(env_file)]) == 0
    assert seen["token"] == "dh_secret"


def test_fatal_startup_exception_is_logged_to_the_file(tmp_path, monkeypatch, restore_logging):
    monkeypatch.delenv("DEVICEHUB_AGENT_TOKEN", raising=False)
    env_file = tmp_path / "agent.env"
    env_file.write_text("DEVICEHUB_AGENT_TOKEN=dh_secret\n", encoding="utf-8")
    log_file = tmp_path / "agent.log"

    def explode(settings):
        raise RuntimeError("startup exploded")

    monkeypatch.setattr(agent_main, "run", explode)

    code = agent_main.main(["--env-file", str(env_file), "--log-file", str(log_file)])

    assert code == 1
    text = log_file.read_text(encoding="utf-8")
    assert "startup exploded" in text and "Traceback" in text


def test_keyboard_interrupt_exits_cleanly(tmp_path, monkeypatch, restore_logging):
    monkeypatch.delenv("DEVICEHUB_AGENT_TOKEN", raising=False)
    env_file = tmp_path / "agent.env"
    env_file.write_text("DEVICEHUB_AGENT_TOKEN=dh_secret\n", encoding="utf-8")

    def interrupt(settings):
        raise KeyboardInterrupt

    monkeypatch.setattr(agent_main, "run", interrupt)
    assert agent_main.main(["--env-file", str(env_file)]) == 0


def test_old_agent_env_with_max_backoff_still_loads(tmp_path, monkeypatch):
    monkeypatch.delenv("DEVICEHUB_AGENT_MAX_BACKOFF_S", raising=False)
    env_file = tmp_path / "agent.env"
    env_file.write_text(
        "DEVICEHUB_AGENT_TOKEN=t\nDEVICEHUB_AGENT_MAX_BACKOFF_S=120\n", encoding="utf-8"
    )
    settings = load_settings(env_file)
    assert settings.max_backoff_s == 120
    assert settings.network_max_backoff_s == 40
