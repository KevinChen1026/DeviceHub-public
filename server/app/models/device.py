from datetime import datetime

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import utcnow
from app.models.base import Base, UTCDateTime

DEVICE_TYPES = ("desktop", "laptop", "nas", "raspberry_pi")

LOCATION_HOME = "home"
LOCATION_REMOTE = "remote"
NETWORK_LOCATIONS = (LOCATION_HOME, LOCATION_REMOTE)


class Device(Base):
    """A managed device (plan 9.1)."""

    __tablename__ = "devices"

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
    power_control: Mapped[str] = mapped_column(String(16), default="none")  # none / ssh
    ssh_user: Mapped[str | None] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
