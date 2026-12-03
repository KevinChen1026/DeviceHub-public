"""Server settings, read from environment variables and the repo-root `.env`."""

import ipaddress
import re
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent


def is_loopback(host: str) -> bool:
    """127.0.0.0/8, ::1 or "localhost". Anything else, 0.0.0.0 included, is not."""
    host = host.strip().strip("[]")
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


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

    # Largest request body accepted, in bytes (core/http.py). The biggest
    # legitimate one, a heartbeat with 32 disks, is a few KB; even with every
    # string at its length limit and \u-escaped it stays under 64 KiB.
    max_body_bytes: int = Field(default=64 * 1024, ge=1024)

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

    # Power actions over SSH (plan 6.2, 14.3). The key is the one whose
    # authorized_keys line on the device forces powerctl.ps1; the server runs
    # `ssh` (an argument list, never a shell) with it. Unset: power control is
    # off. known_hosts unset: ssh's default file. Host keys are always checked.
    ssh_path: str = "ssh"
    ssh_key_path: Path | None = None
    ssh_known_hosts_path: Path | None = None
    # One ssh run, and how long a sleeping device is waited for to go offline.
    # Both are power_bot's, measured on the desktop. Keep ssh_timeout_s above
    # the ConnectTimeout of 10.
    ssh_timeout_s: float = Field(default=20, gt=10)
    sleep_timeout_s: float = Field(default=40, gt=0)
    # Shutdown (plan 6.2): after the countdown and the cancel window, how long a
    # device that is still up is waited for; how long the user has to confirm a
    # forced shutdown; how long a forced one is waited for. The countdown itself
    # (20 s) and the cancel window (17 s) belong to powerctl.ps1: core/power.py.
    shutdown_timeout_s: float = Field(default=60, gt=0)
    confirm_window_s: float = Field(default=300, gt=0)
    force_timeout_s: float = Field(default=45, gt=0)
    # Seconds between probes while waiting for a device to go offline.
    power_probe_interval_s: float = Field(default=3, gt=0)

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
    # Finished remote tasks (wake and later power actions); a task that has not
    # finished is never deleted.
    task_retention_days: int = Field(default=365, ge=30)

    # Daily database backups (plan 11.5). Unset, BACKUP_DIR is `backups/` next
    # to the database: server/data/backups with the default DB_PATH.
    backup_dir: Path | None = None
    # Local time in `timezone`. "off" leaves only the 設定 page's 立即備份.
    backup_time: str = "03:30"
    backup_keep: int = Field(default=7, ge=1)
    # Second copy: the mount point of a NAS share. A directory that is not a
    # mount point is never written to.
    backup_copy_dir: Path | None = None
    # A copy that has not finished after this long is recorded as failed; a
    # hung NAS mount then cannot hold up the backup record, the next backup or
    # a service stop. The copy thread itself cannot be stopped and is left to
    # end on its own; no new copy starts while it is still running.
    backup_copy_timeout_s: float = Field(default=120, gt=0)
    # How long the results of past backups (the `backups` table) are kept.
    backup_history_retention_days: int = Field(default=365, ge=30)

    @field_validator(
        "backup_dir", "backup_copy_dir", "ssh_key_path", "ssh_known_hosts_path", mode="before"
    )
    @classmethod
    def _blank_path(cls, value):
        # `DEVICEHUB_BACKUP_COPY_DIR=` in .env means "not set", not the current directory.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("dev_user")
    @classmethod
    def _strip_dev_user(cls, value: str) -> str:
        # `DEVICEHUB_DEV_USER= ` (blank with a space) must stay "not set".
        return value.strip()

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
        if not is_loopback(self.host):
            # The Tailscale identity header is trusted only because nothing but
            # tailscaled (`tailscale serve`) can reach a loopback socket. On any
            # other address, anyone who can connect can claim to be any user.
            extra = (
                " DEVICEHUB_DEV_USER is set too: it bypasses user authentication and is "
                "for local development only."
                if self.dev_user
                else ""
            )
            raise RuntimeError(
                f"DEVICEHUB_HOST={self.host!r} is not a loopback address. DeviceHub must bind "
                "to 127.0.0.1 (or ::1) and be reached through `tailscale serve`." + extra
            )
