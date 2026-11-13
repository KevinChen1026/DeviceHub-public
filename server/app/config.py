"""Server settings, read from environment variables and the repo-root `.env`."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DEVICEHUB_",
        env_file=REPO_ROOT / ".env",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8000
    db_path: Path = SERVER_DIR / "data" / "devicehub.db"

    # Comma separated Tailscale logins.
    allowed_users: str = ""
    # Local development only: identity used when no Tailscale header is present.
    dev_user: str = ""

    agent_timeout_s: int = Field(default=90, gt=0)
    flush_interval_s: int = Field(default=60, gt=0)

    # Reachability checks (plan 5.3). A device counts as unreachable only after
    # `offline_after_failures` probes in a row have failed.
    probe_interval_s: int = Field(default=15, gt=0)
    probe_timeout_s: float = Field(default=3, gt=0)
    offline_after_failures: int = Field(default=3, gt=0)

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.db_path.as_posix()}"

    @property
    def allowed_user_set(self) -> frozenset[str]:
        return frozenset(u.strip().lower() for u in self.allowed_users.split(",") if u.strip())

    def check(self) -> None:
        """Refuse configurations that would silently disable authentication."""
        if self.dev_user and self.host not in LOOPBACK_HOSTS:
            raise RuntimeError(
                "DEVICEHUB_DEV_USER is set while DEVICEHUB_HOST is not a loopback address. "
                "DEV_USER bypasses user authentication and is for local development only."
            )
