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


class MetricPointOut(BaseModel):
    # Start of the bucket. avg/min/max are null when the bucket has no data.
    t: datetime
    avg: float | None
    min: float | None
    max: float | None


class MetricSeriesOut(BaseModel):
    device_id: int
    metric: str
    # percent / bytes_per_second
    unit: str
    range: str
    # Bucket width; 86400 means local calendar days (the last one is today).
    bucket_s: int
    start: datetime
    end: datetime
    points: list[MetricPointOut]


class DiskOut(BaseModel):
    mount: str
    used_bytes: int
    total_bytes: int


class DisksOut(BaseModel):
    device_id: int
    # When the disks were reported; null with `disks` when never reported.
    collected_at: datetime | None
    disks: list[DiskOut] | None
