"""Agent <-> server payloads.

Both sides import these models, so a field change here is a protocol change:
bump PROTOCOL_VERSION and keep the previous version in
SUPPORTED_PROTOCOL_VERSIONS until every agent has been updated.

Unknown fields are ignored on purpose so an older server keeps accepting a
newer agent (and the other way round) for additive changes.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

PROTOCOL_VERSION = 1
SUPPORTED_PROTOCOL_VERSIONS = frozenset({1})


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class DiskUsage(_Model):
    mount: str = Field(max_length=255)
    used_bytes: int = Field(ge=0)
    total_bytes: int = Field(gt=0)


class Metrics(_Model):
    cpu_percent: float = Field(ge=0, le=100)
    ram_used_bytes: int = Field(ge=0)
    ram_total_bytes: int = Field(gt=0)
    # Optional so agents that predate them stay valid (no protocol bump needed).
    # None on the first heartbeat: a rate needs two counter readings.
    net_rx_bps: float | None = Field(default=None, ge=0)
    net_tx_bps: float | None = Field(default=None, ge=0)
    # Only reported where they can be read (the DeviceHub server itself, on
    # Linux). None means "not measured", never zero.
    cpu_temp_c: float | None = Field(default=None, ge=-100, le=300)
    disk_write_bps: float | None = Field(default=None, ge=0)
    # Sent every few minutes, not with every heartbeat (plan 4.2). None means
    # "not in this heartbeat"; an empty list means the device has no disks.
    disks: list[DiskUsage] | None = Field(default=None, max_length=32)


class Heartbeat(_Model):
    """Sent by an agent every few seconds.

    There is deliberately no device id: the server derives the device from the
    agent token, so an agent cannot report on behalf of another device.
    """

    protocol_version: int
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
