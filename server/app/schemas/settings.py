"""Device settings as edited on the 設定 page."""

import ipaddress
import re
import unicodedata
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import POWER_CONTROL_SSH, SSH_USER

DeviceType = Literal["desktop", "laptop", "nas", "raspberry_pi"]
NetworkLocation = Literal["home", "remote"]
PowerControl = Literal["none", "ssh"]

# Patterns end in \Z, not $ (which also matches before a trailing newline), and
# are ASCII-only: with IGNORECASE alone [a-z] also matches U+017F and U+212A.
# One DNS label; a host name is one or more of them separated by dots.
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)\Z", re.IGNORECASE | re.ASCII)
_MAC = re.compile(r"^[0-9a-f]{2}([:-]?)[0-9a-f]{2}(\1[0-9a-f]{2}){4}\Z", re.IGNORECASE | re.ASCII)
# An IPv6 zone ID ("fe80::1%eth0") is passed to ssh and written to logs. Python
# accepts any character after the %, so it is held to an interface name's: the
# longest on Linux is 15 characters; Windows uses numbers.
_ZONE_ID = re.compile(r"[A-Za-z0-9_.-]{1,15}")
# 39 for IPv6, the "%", up to 15 for the zone ID, and room to spare.
ADDRESS_MAX_LENGTH = 64
IPV4_MAX_LENGTH = 15
MAC_MAX_LENGTH = 17  # AA:BB:CC:DD:EE:FF


# Characters a name may not contain: controls and line breaks (Cc, Zl, Zp),
# format characters such as zero-width spaces, joiners and direction marks
# (Cf), and private-use and surrogate code points (Co, Cs). Names that look
# the same must be the same name. Unassigned code points (Cn) are allowed: a
# Python older than the user's keyboard would refuse new emoji.
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs", "Zl", "Zp"})
# Space separators other than the plain space (no-break, ideographic, ...) are
# allowed inside a name but strip() already removes them at either end. These
# render as nothing or almost nothing, so they are refused as well.
_HIDDEN_CHARS = frozenset("ᅟᅠㅤﾠ⠀")


# Unicode's Default_Ignorable_Code_Point property, which Python does not expose:
# characters a renderer draws as nothing. The ones in Cf and the fillers above
# are refused outright; the rest (combining grapheme joiner, variation
# selectors, Mongolian free variation selectors, Khmer inherent vowels, tag
# characters) are Mn and stay allowed, because an emoji needs U+FE0F. They do
# not count when two names are compared: "ab" and "a" + U+034F + "b" are the
# same name.
_DEFAULT_IGNORABLE = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
# Marks that attach to the character before them.
_COMBINING_CATEGORIES = frozenset({"Mn", "Mc", "Me"})


def _default_ignorable(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _DEFAULT_IGNORABLE)


def normalize_name(value: str) -> str:
    """A device name as stored: NFC, without surrounding whitespace."""
    return unicodedata.normalize("NFC", value).strip()


def name_problem(value: str) -> str | None:
    """Why `value` cannot be a device name (shown to the user), or None."""
    for char in value:
        if unicodedata.category(char) in _HIDDEN_CATEGORIES or char in _HIDDEN_CHARS:
            if char in "\r\n  ":
                return "名稱不能包含換行"
            return f"名稱不能包含看不見的字元或控制字元（U+{ord(char):04X}）"
    if value and unicodedata.category(value[0]) in _COMBINING_CATEGORIES:
        return f"名稱不能以組合字元開頭（U+{ord(value[0]):04X}）"
    if value and not name_key(value):
        return "名稱不能只有看不見的字元"
    return None


def name_key(name: str) -> str:
    """What two names must differ in to be different devices: case does not
    count, nor do characters that are drawn as nothing."""
    visible = "".join(char for char in normalize_name(name) if not _default_ignorable(char))
    return visible.casefold()


def parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """`value` as an address; ValueError when it is not one.

    Unlike ipaddress.ip_address(), an IPv6 zone ID has to be a plain interface
    name or number, so a value cannot carry a NUL, a newline or an "@" on to
    ssh and the logs.
    """
    address = ipaddress.ip_address(value)
    zone = getattr(address, "scope_id", None)
    if zone is not None and not _ZONE_ID.fullmatch(zone):
        raise ValueError(f"invalid IPv6 zone ID in {value!r}")
    return address


def valid_hostname(value: str) -> bool:
    """Whether `value` is a host name: DNS labels separated by dots (one trailing
    dot allowed), ASCII letters, digits and inner hyphens only."""
    labels = value.removesuffix(".").split(".")
    return all(_LABEL.match(label) for label in labels)


def _blank_to_none(value):
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


class DeviceSettingsIn(BaseModel):
    """Everything the form edits. Addresses are stored exactly where given.

    The body of POST /api/settings/devices, which may leave optional fields
    out (they take the defaults here). PUT takes DeviceSettingsReplace, which
    requires every field.

    Names are NFC-normalised and stripped; one with a line break, control or
    invisible character is refused. Two devices may not have names that
    differ only in case (checked against the database, core/names.py).
    """

    name: str = Field(min_length=1, max_length=64)
    device_type: DeviceType
    # home: same LAN as the Pi, probed on lan_ip, can be woken with WOL.
    # remote: only over Tailscale, probed on tailscale_address.
    network_location: NetworkLocation
    lan_ip: str | None = Field(default=None, max_length=ADDRESS_MAX_LENGTH)
    tailscale_address: str | None = Field(default=None, max_length=255)
    mac_address: str | None = Field(default=None, max_length=MAC_MAX_LENGTH)
    # Where the magic packet is sent; empty uses DEVICEHUB_WOL_BROADCAST.
    wol_broadcast: str | None = Field(default=None, max_length=IPV4_MAX_LENGTH)
    probe_port: int | None = Field(default=None, ge=1, le=65535)
    rdp_port: int | None = Field(default=None, ge=1, le=65535)
    wol_enabled: bool = False
    enabled: bool = True
    # The machine DeviceHub runs on (plan 10.2). At most one device; the API
    # checks that, since it depends on the other devices.
    is_server: bool = False
    # How the server puts the device to sleep or shuts it down: ssh needs a
    # user, and the server's SSH key (DEVICEHUB_SSH_KEY_PATH) on the device.
    power_control: PowerControl = "none"
    ssh_user: str | None = Field(default=None, max_length=64)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value):
        return normalize_name(value) if isinstance(value, str) else value

    @field_validator("name")
    @classmethod
    def _visible_name(cls, value: str) -> str:
        bad = name_problem(value)
        if bad:
            raise ValueError(bad)
        return value

    @field_validator(
        "lan_ip", "tailscale_address", "mac_address", "wol_broadcast", "ssh_user", mode="before"
    )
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
            address = parse_ip(value)
        except ValueError:
            raise ValueError("區網 IP 格式不正確，例如 192.168.0.123") from None
        # ::ffff:255.255.255.255 is the same address as 255.255.255.255.
        mapped = getattr(address, "ipv4_mapped", None)
        for candidate in (address, mapped) if mapped is not None else (address,):
            if candidate.is_unspecified:
                raise ValueError("區網 IP 不能是 0.0.0.0 或 ::，請填設備實際的位址")
            if candidate.is_multicast:
                raise ValueError("區網 IP 不能是群播位址，請填設備實際的位址")
            if candidate == ipaddress.IPv4Address("255.255.255.255"):
                raise ValueError("區網 IP 不能是廣播位址 255.255.255.255，請填設備實際的位址")
        return str(address)

    @field_validator("ssh_user")
    @classmethod
    def _ssh_user(cls, value: str | None) -> str | None:
        if value is not None and not SSH_USER.match(value):
            raise ValueError("SSH 使用者只能用英數字、底線、點與連字號，且不能以連字號開頭")
        return value

    @field_validator("wol_broadcast")
    @classmethod
    def _broadcast(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            address = ipaddress.IPv4Address(value)
        except ValueError:
            raise ValueError("廣播位址格式不正確，例如 192.168.0.255") from None
        if address.is_unspecified or address.is_multicast:
            raise ValueError("廣播位址不能是 0.0.0.0 或群播位址，例如 192.168.0.255")
        return str(address)

    @field_validator("tailscale_address")
    @classmethod
    def _tailscale(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return str(parse_ip(value))
        except ValueError:
            pass
        if not valid_hostname(value.rstrip(".")):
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
        if self.power_control == POWER_CONTROL_SSH:
            if self.is_server:
                raise ValueError("DeviceHub 伺服器本身不能設定電源控制")
            if self.ssh_user is None:
                raise ValueError("SSH 電源控制需要填寫 SSH 使用者")
        return self


class DeviceSettingsReplace(DeviceSettingsIn):
    """The body of PUT /api/settings/devices/{id}: every field, none optional.

    PUT replaces the whole record, so a body that leaves a field out is
    refused (422, one "missing" error per field) instead of quietly resetting
    it. Same fields, constraints and validators as DeviceSettingsIn; only the
    defaults are gone (tests/test_settings_put.py checks they stay in step).
    """

    lan_ip: str | None = Field(max_length=ADDRESS_MAX_LENGTH)
    tailscale_address: str | None = Field(max_length=255)
    mac_address: str | None = Field(max_length=MAC_MAX_LENGTH)
    wol_broadcast: str | None = Field(max_length=IPV4_MAX_LENGTH)
    probe_port: int | None = Field(ge=1, le=65535)
    rdp_port: int | None = Field(ge=1, le=65535)
    wol_enabled: bool
    enabled: bool
    is_server: bool
    power_control: PowerControl
    ssh_user: str | None = Field(max_length=64)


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
    power_control: str
    ssh_user: str | None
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
    # Newest first.
    entries: list[AuditEntryOut]
    # Whether older entries exist beyond this page.
    has_more: bool = False
    # Pass as ?before= to get the next (older) page; null on the last page.
    next_before: int | None = None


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
