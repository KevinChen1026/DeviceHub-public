"""Agent <-> server payloads.

Both sides import these models, so a field change here is a protocol change:
bump PROTOCOL_VERSION and keep the previous version in
SUPPORTED_PROTOCOL_VERSIONS until every agent has been updated.

Unknown fields are ignored on purpose so an older server keeps accepting a
newer agent (and the other way round) for additive changes.
"""

import math
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

PROTOCOL_VERSION = 1
SUPPORTED_PROTOCOL_VERSIONS = frozenset({1})

# Upper bounds. Every number an agent sends ends up in SQLite, whose INTEGER is
# a signed 64-bit value: one larger number makes the whole batched write fail.
# 2**60 bytes is an exbibyte, far beyond any RAM or disk, and fits with room to
# spare. A rate of 10**15 B/s (8 Pbit/s) is equally out of reach.
MAX_BYTES = 2**60
MAX_RATE_BPS = 10.0**15
MAX_PROTOCOL_VERSION = 2**31 - 1


def _non_finite_as_text(value: Any) -> Any:
    # NaN and infinity are rejected (allow_inf_nan=False), but a validation
    # error echoes its input, and a NaN in FastAPI's 422 body cannot be
    # serialised to JSON: the client would get a 500 instead. As text ("nan",
    # "inf") the same check still rejects it and the error stays printable.
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    return value


# A float that must be a finite number.
Finite = BeforeValidator(_non_finite_as_text)


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


class DiskUsage(_Model):
    mount: str = Field(max_length=255)
    used_bytes: int = Field(ge=0, le=MAX_BYTES)
    total_bytes: int = Field(gt=0, le=MAX_BYTES)


class Metrics(_Model):
    cpu_percent: Annotated[float, Finite] = Field(ge=0, le=100)
    ram_used_bytes: int = Field(ge=0, le=MAX_BYTES)
    ram_total_bytes: int = Field(gt=0, le=MAX_BYTES)
    # Optional so agents that predate them stay valid (no protocol bump needed).
    # None on the first heartbeat: a rate needs two counter readings.
    net_rx_bps: Annotated[float | None, Finite] = Field(default=None, ge=0, le=MAX_RATE_BPS)
    net_tx_bps: Annotated[float | None, Finite] = Field(default=None, ge=0, le=MAX_RATE_BPS)
    # Only reported where they can be read (the DeviceHub server itself, on
    # Linux). None means "not measured", never zero.
    cpu_temp_c: Annotated[float | None, Finite] = Field(default=None, ge=-100, le=300)
    disk_write_bps: Annotated[float | None, Finite] = Field(default=None, ge=0, le=MAX_RATE_BPS)
    # Sent every few minutes, not with every heartbeat (plan 4.2). None means
    # "not in this heartbeat"; an empty list means the device has no disks.
    disks: list[DiskUsage] | None = Field(default=None, max_length=32)


class Heartbeat(_Model):
    """Sent by an agent every few seconds.

    There is deliberately no device id: the server derives the device from the
    agent token, so an agent cannot report on behalf of another device.
    """

    # Stored with the device's status, so bounded like every other integer.
    protocol_version: int = Field(ge=0, le=MAX_PROTOCOL_VERSION)
    agent_version: str = Field(max_length=32)
    hostname: str = Field(max_length=255)
    os_name: str = Field(max_length=64)
    os_version: str = Field(max_length=128)
    # Agent clock, kept for reference only. The server uses its own receive time.
    collected_at: datetime
    metrics: Metrics | None = None


class AgentTask(_Model):
    """A whitelisted task for the agent to run (pull model, later phases)."""

    id: int
    action: str
    params: dict = Field(default_factory=dict)


class HeartbeatResponse(_Model):
    server_time: datetime
    protocol_version: int
    tasks: list[AgentTask] = Field(default_factory=list)
