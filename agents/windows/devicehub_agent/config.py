"""Agent settings, read from environment variables and `agents/windows/.env`."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

AGENT_DIR = Path(__file__).resolve().parents[1]


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DEVICEHUB_AGENT_",
        env_file=AGENT_DIR / ".env",
        extra="ignore",
    )

    server_url: str = "http://127.0.0.1:8000"
    token: str = ""
    interval_s: float = Field(default=15, ge=5)
    # Upper bound for the retry delay while the server is unreachable.
    max_backoff_s: float = Field(default=300, ge=5)
    request_timeout_s: float = Field(default=10, gt=0)
