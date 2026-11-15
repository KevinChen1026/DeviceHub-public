"""Server settings, read from environment variables and the repo-root `.env`."""

import re
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

# DEVICEHUB_BACKUP_TIME: 24-hour HH:MM, or "off" for no scheduled backups.
BACKUP_TIME_OFF = "off"
_BACKUP_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DEVICEHUB_",
        env_file=REPO_ROOT / ".env",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8000
    db_path: Path = SERVER_DIR / "data" / "devicehub.db"
    # Agent installers (DeviceHub-Agent-Setup-<version>.exe) offered on the 設定 page.
    # deploy/windows/build-agent-installer.ps1 -Upload copies them here.
    downloads_dir: Path = SERVER_DIR / "data" / "downloads"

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

    # How often the server collects metrics about the device it runs on, the
    # one ticked as 「這台是 DeviceHub 伺服器」 (plan 10.2). Must stay well under
    # agent_timeout_s, like an agent's heartbeat interval.
    self_interval_s: int = Field(default=15, gt=0)

    # Wake-on-LAN (plan 6.1). After the packets, the device is probed every
    # `wol_probe_interval_s` until `wol_timeout_s` has passed; both values are
    # power_bot's, measured on the desktop.
    wol_timeout_s: float = Field(default=90, gt=0)
    wol_probe_interval_s: float = Field(default=3, gt=0)
    # Where magic packets go for devices without their own broadcast address.
    wol_broadcast: str = "255.255.255.255"

    # Daily rollups and the 30-day chart buckets follow local days.
    timezone: str = "Asia/Taipei"

    # Rollups and retention (plan 4.3). Rollups run every `rollup_interval_s`;
    # retention cleanup once a day.
    rollup_interval_s: int = Field(default=300, gt=0)
    # The first run happens right at startup. Tests turn this off: that run uses
    # the real clock and would race the rows a test adds for its own clock.
    rollup_on_start: bool = True
    raw_retention_days: int = Field(default=7, ge=7)
    rollup_5m_retention_days: int = Field(default=90, ge=30)
    rollup_1d_retention_days: int = Field(default=730, ge=365)
    status_history_retention_days: int = Field(default=730, ge=30)
    # Who changed which device or token (the 設定 page's 操作紀錄).
    audit_retention_days: int = Field(default=730, ge=30)

    # Daily database backups (plan 11.5). Unset, BACKUP_DIR is `backups/` next
    # to the database: server/data/backups with the default DB_PATH.
    backup_dir: Path | None = None
    # Local time in `timezone`. "off" leaves only the 設定 page's 立即備份.
    backup_time: str = "03:30"
    backup_keep: int = Field(default=7, ge=1)
    # Second copy: the mount point of a NAS share. A directory that is not a
    # mount point is never written to.
    backup_copy_dir: Path | None = None
    # How long the results of past backups (the `backups` table) are kept.
    backup_history_retention_days: int = Field(default=365, ge=30)

    @field_validator("backup_dir", "backup_copy_dir", mode="before")
    @classmethod
    def _blank_path(cls, value):
        # `DEVICEHUB_BACKUP_COPY_DIR=` in .env means "not set", not the current directory.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("backup_time")
    @classmethod
    def _backup_time(cls, value: str) -> str:
        value = value.strip().lower()
        if value != BACKUP_TIME_OFF and not _BACKUP_TIME.match(value):
            raise ValueError('must be HH:MM in 24-hour time, for example 03:30, or "off"')
        return value

    @property
    def backup_path(self) -> Path:
        return self.backup_dir or self.db_path.parent / "backups"

    @property
    def backup_clock(self) -> time | None:
        """When the daily backup runs, local time; None when it is switched off."""
        if self.backup_time == BACKUP_TIME_OFF:
            return None
        hour, minute = self.backup_time.split(":")
        return time(int(hour), int(minute))

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.db_path.as_posix()}"

    @property
    def allowed_user_set(self) -> frozenset[str]:
        return frozenset(u.strip().lower() for u in self.allowed_users.split(",") if u.strip())

    def check(self) -> None:
        """Refuse configurations that would silently disable authentication."""
        self.tz  # noqa: B018 - raises ZoneInfoNotFoundError for an unknown name
        if self.dev_user and self.host not in LOOPBACK_HOSTS:
            raise RuntimeError(
                "DEVICEHUB_DEV_USER is set while DEVICEHUB_HOST is not a loopback address. "
                "DEV_USER bypasses user authentication and is for local development only."
            )
