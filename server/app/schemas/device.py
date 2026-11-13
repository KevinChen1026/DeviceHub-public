from datetime import datetime

from pydantic import BaseModel


class DeviceOut(BaseModel):
    id: int
    name: str
    device_type: str
    hostname: str | None
    os_name: str | None
    os_version: str | None
    # online / partial / offline / unknown (plan 5.3), and why (app.core.status).
    status: str
    status_reason: str
    status_since: datetime | None
    # ok / fail / unknown, or None when the device has no probe target.
    network_status: str | None
    # ok / timeout / unknown.
    agent_status: str
    expects_agent: bool
    last_seen_at: datetime | None
    seconds_since_seen: float | None
    agent_version: str | None
    agent_needs_update: bool
    cpu_percent: float | None
    ram_used_bytes: int | None
    ram_total_bytes: int | None


class DeviceListOut(BaseModel):
    server_time: datetime
    devices: list[DeviceOut]


class StatusChangeOut(BaseModel):
    from_status: str
    to_status: str
    reason: str | None
    changed_at: datetime


class StatusHistoryOut(BaseModel):
    device_id: int
    changes: list[StatusChangeOut]
