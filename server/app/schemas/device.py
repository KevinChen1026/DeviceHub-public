from datetime import datetime

from pydantic import BaseModel


class DeviceOut(BaseModel):
    id: int
    name: str
    device_type: str
    hostname: str | None
    os_name: str | None
    os_version: str | None
    # ok / timeout / unknown. The full status matrix (plan 5.3) comes later.
    agent_status: str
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
