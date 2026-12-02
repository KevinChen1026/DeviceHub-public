import re
from datetime import datetime

from sqlalchemy import Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import utcnow
from app.models.base import Base, UTCDateTime

DEVICE_TYPES = ("desktop", "laptop", "nas", "raspberry_pi")

LOCATION_HOME = "home"
LOCATION_REMOTE = "remote"
NETWORK_LOCATIONS = (LOCATION_HOME, LOCATION_REMOTE)

# How the server puts a device to sleep or shuts it down (plan 6.2): not at all,
# or over SSH to a forced powerctl.ps1.
POWER_CONTROL_NONE = "none"
POWER_CONTROL_SSH = "ssh"
POWER_CONTROLS = (POWER_CONTROL_NONE, POWER_CONTROL_SSH)

# What may be an SSH user: a Windows account name. No leading '-', so it can
# never be read as an option; nothing a shell or ssh would treat specially.
# \Z, not $: "$" also matches before a trailing newline.
SSH_USER = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}\Z")


class Device(Base):
    """A managed device (plan 9.1)."""

    __tablename__ = "devices"
    __table_args__ = (
        # At most one device is the server itself, whatever the API lets through.
        Index(
            "ux_devices_single_server",
            "is_server",
            unique=True,
            sqlite_where=text("is_server = 1"),
        ),
        # An id is never handed out again after its device is deleted.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    device_type: Mapped[str] = mapped_column(String(32))  # desktop / laptop / nas / raspberry_pi
    hostname: Mapped[str | None] = mapped_column(String(255))
    os_name: Mapped[str | None] = mapped_column(String(64))
    os_version: Mapped[str | None] = mapped_column(String(128))
    # home: on the same LAN as the Pi, probed on lan_ip, can be woken by WOL.
    # remote: only reachable over Tailscale, probed on tailscale_address.
    network_location: Mapped[str] = mapped_column(String(16), default=LOCATION_HOME)
    tailscale_node_id: Mapped[str | None] = mapped_column(String(64))
    tailscale_address: Mapped[str | None] = mapped_column(String(255))
    lan_ip: Mapped[str | None] = mapped_column(String(45))
    mac_address: Mapped[str | None] = mapped_column(String(17))
    wol_broadcast: Mapped[str | None] = mapped_column(String(45))
    wol_enabled: Mapped[bool] = mapped_column(default=False)
    probe_port: Mapped[int | None]
    rdp_port: Mapped[int | None]
    power_control: Mapped[str] = mapped_column(String(16), default=POWER_CONTROL_NONE)
    ssh_user: Mapped[str | None] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(default=True)
    # The machine DeviceHub itself runs on: collected in-process, no agent, no
    # token, no probe (plan 10.2).
    is_server: Mapped[bool] = mapped_column(default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
