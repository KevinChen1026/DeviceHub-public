"""Device settings as edited on the 設定 page."""

import ipaddress
import re
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DeviceType = Literal["desktop", "laptop", "nas", "raspberry_pi"]
NetworkLocation = Literal["home", "remote"]

# One DNS label; a host name is one or more of them separated by dots.
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$", re.IGNORECASE)
_MAC = re.compile(r"^[0-9a-f]{2}([:-]?)[0-9a-f]{2}(\1[0-9a-f]{2}){4}$", re.IGNORECASE)


def _blank_to_none(value):
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


class DeviceSettingsIn(BaseModel):
    """Everything the form edits. Addresses are stored exactly where given.

    PUT /api/settings/devices/{id} replaces the whole record with this model:
    a field left out is reset to its default here (empty address, the
    default for the flags), not kept as it was. Send every field, as the
    dashboard and `devicehub-admin` do; POST may leave optional ones out.
    """

    name: str = Field(min_length=1, max_length=64)
    device_type: DeviceType
    # home: same LAN as the Pi, probed on lan_ip, can be woken with WOL.
    # remote: only over Tailscale, probed on tailscale_address.
    network_location: NetworkLocation
    lan_ip: str | None = None
    tailscale_address: str | None = Field(default=None, max_length=255)
    mac_address: str | None = None
    # Where the magic packet is sent; empty uses DEVICEHUB_WOL_BROADCAST.
    wol_broadcast: str | None = None
    probe_port: int | None = Field(default=None, ge=1, le=65535)
    rdp_port: int | None = Field(default=None, ge=1, le=65535)
    wol_enabled: bool = False
    enabled: bool = True
    # The machine DeviceHub runs on (plan 10.2). At most one device; the API
    # checks that, since it depends on the other devices.
    is_server: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("lan_ip", "tailscale_address", "mac_address", "wol_broadcast", mode="before")
    @classmethod
    def _blank(cls, value):
        return _blank_to_none(value)

    @field_validator("probe_port", "rdp_port", mode="before")
    @classmethod
    def _blank_port(cls, value):
        return None if value in ("", None) else value

    @field_validator("lan_ip")
    @classmethod
    def _lan_ip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            raise ValueError("區網 IP 格式不正確，例如 192.168.0.123") from None
        if address.is_unspecified:
            raise ValueError("區網 IP 不能是 0.0.0.0 或 ::，請填設備實際的位址")
        if address.is_multicast:
            raise ValueError("區網 IP 不能是群播位址，請填設備實際的位址")
        if address == ipaddress.IPv4Address("255.255.255.255"):
            raise ValueError("區網 IP 不能是廣播位址 255.255.255.255，請填設備實際的位址")
        return str(address)

    @field_validator("wol_broadcast")
    @classmethod
    def _broadcast(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return str(ipaddress.IPv4Address(value))
        except ValueError:
            raise ValueError("廣播位址格式不正確，例如 192.168.0.255") from None

    @field_validator("tailscale_address")
    @classmethod
    def _tailscale(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
        labels = value.rstrip(".").split(".")
        if not all(_LABEL.match(label) for label in labels):
            raise ValueError("Tailscale 位址需為 IP 或主機名稱，例如 laptop.tail1234.ts.net")
        return value.rstrip(".").lower()

    @field_validator("mac_address")
    @classmethod
    def _mac(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _MAC.match(value):
            raise ValueError("MAC 位址格式不正確，例如 AA:BB:CC:DD:EE:FF")
        digits = re.sub(r"[^0-9a-f]", "", value.lower())
        return ":".join(digits[i : i + 2] for i in range(0, 12, 2)).upper()

    @model_validator(mode="after")
    def _by_location(self) -> Self:
        # Which fields apply follows from where the user says the device is.
        if self.network_location == "home":
            if self.lan_ip is None:
                raise ValueError("家中設備需要填寫區網 IP")
        else:
            if self.tailscale_address is None:
                raise ValueError("外地設備需要填寫 Tailscale 位址")
            # LAN-only settings do not apply away from home (WOL cannot cross networks).
            self.lan_ip = None
            self.mac_address = None
            self.wol_broadcast = None
            self.wol_enabled = False
        if self.wol_enabled and self.mac_address is None:
            raise ValueError("啟用 Wake-on-LAN 需要填寫 MAC 位址")
        return self


class DeviceSettingsOut(BaseModel):
    id: int
    name: str
    device_type: str
    network_location: str
    lan_ip: str | None
    tailscale_address: str | None
    mac_address: str | None
    wol_broadcast: str | None
    probe_port: int | None
    rdp_port: int | None
    wol_enabled: bool
    enabled: bool
    is_server: bool
    # Whether an agent token can be issued for it: not for devices without an
    # agent, nor for the server itself.
    takes_agent_token: bool
    # Read-only here until power control moves into the server (Phase 3).
    power_control: str
    # "host:port" the monitor connects to, derived from the location.
    probe_target: str | None
    created_at: datetime
    updated_at: datetime


class DeviceSettingsListOut(BaseModel):
    devices: list[DeviceSettingsOut]


class TokenOut(BaseModel):
    id: int
    token_type: str
    name: str
    device_id: int | None
    device_name: str | None
    # First characters of the token, to tell tokens apart; never the whole token.
    token_prefix: str
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None


class TokenListOut(BaseModel):
    tokens: list[TokenOut]


class TokensRemovedOut(BaseModel):
    removed: int


class AuditEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    occurred_at: datetime
    actor: str
    action: str
    subject: str
    detail: str | None


class AuditListOut(BaseModel):
    entries: list[AuditEntryOut]


class BackupOut(BaseModel):
    """One row of `backups` (plan 9.11)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    started_at: datetime
    finished_at: datetime
    trigger: str
    requested_by: str
    status: str
    file_name: str | None
    size_bytes: int | None
    copy_status: str
    error_message: str | None


class BackupFileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    size_bytes: int
    modified_at: datetime


class BackupStatusOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    latest: BackupOut | None
    last_success_at: datetime | None
    # No successful backup in the last 26 hours, or the latest one failed.
    stale: bool
    running: bool
    # Backups kept in the local directory, newest first.
    files: list[BackupFileOut]
    copy_configured: bool
    # "HH:MM" local time, or null when scheduled backups are switched off.
    schedule_time: str | None
    keep: int


class BackupRunOut(BaseModel):
    backup: BackupOut
    # False when another backup was already running: `backup` is that one.
    started: bool


class IssuedTokenOut(BaseModel):
    """Returned once, when the token is created. Only its hash is stored."""

    token: str
    info: TokenOut
