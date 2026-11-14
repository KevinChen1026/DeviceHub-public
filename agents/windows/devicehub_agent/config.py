"""Agent settings, read from environment variables and an env file.

Which env file is used (first match wins):

1. `--env-file` on the command line (the installed scheduled task passes
   `C:\\ProgramData\\DeviceHub\\agent.env`).
2. The `DEVICEHUB_AGENT_ENV_FILE` environment variable.
3. `agents/windows/.env` in the source tree (local development).

Environment variables always override values from the file.
"""

import os
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

AGENT_DIR = Path(__file__).resolve().parents[1]
DEV_ENV_FILE = AGENT_DIR / ".env"
ENV_FILE_VAR = "DEVICEHUB_AGENT_ENV_FILE"


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DEVICEHUB_AGENT_",
        env_file=DEV_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    server_url: str = "http://127.0.0.1:8000"
    token: str = ""
    interval_s: float = Field(default=15, ge=5)
    # Disk usage changes slowly, so it rides along only every few minutes.
    disk_interval_s: float = Field(default=300, ge=15)
    # Upper bound for the retry delay while the server is unreachable.
    max_backoff_s: float = Field(default=300, ge=5)
    request_timeout_s: float = Field(default=10, gt=0)


def resolve_env_file(cli_value: str | None, environ: dict[str, str] | None = None) -> Path:
    """Return the env file to read; see the module docstring for the order."""
    environ = os.environ if environ is None else environ
    if cli_value:
        return Path(cli_value)
    if environ.get(ENV_FILE_VAR):
        return Path(environ[ENV_FILE_VAR])
    return DEV_ENV_FILE


def load_settings(env_file: Path) -> AgentSettings:
    return AgentSettings(_env_file=env_file)
