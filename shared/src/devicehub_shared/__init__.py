"""Protocol shared by the DeviceHub server and its agents."""

from devicehub_shared.protocol import (
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    AgentTask,
    DiskUsage,
    Heartbeat,
    HeartbeatResponse,
    Metrics,
)

__all__ = [
    "PROTOCOL_VERSION",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "AgentTask",
    "DiskUsage",
    "Heartbeat",
    "HeartbeatResponse",
    "Metrics",
]
