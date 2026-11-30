from datetime import datetime

from pydantic import BaseModel


class DiskOut(BaseModel):
    mount: str
    used_bytes: int
    total_bytes: int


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
    # The machine DeviceHub runs on: its "agent" is the server process itself,
    # and it is never probed (plan 10.2).
    is_server: bool
    last_seen_at: datetime | None
    seconds_since_seen: float | None
    agent_version: str | None
    agent_needs_update: bool
    cpu_percent: float | None
    ram_used_bytes: int | None
    ram_total_bytes: int | None
    # Network rate from the latest heartbeat; null on the first one.
    net_rx_bps: float | None
    net_tx_bps: float | None
    # Only from devices that can measure them (so far the server itself); null otherwise.
    cpu_temp_c: float | None
    disk_write_bps: float | None
    # The C: drive or /, else the first disk reported; null when no disks are known.
    system_disk: DiskOut | None


class DeviceDetailOut(DeviceOut):
    """One device with what the detail page shows beyond the list."""

    # "host:port" the monitor connects to, or null without a probe target.
    probe_target: str | None
    consecutive_failures: int
    # Failed probes in a row before the network counts as down.
    offline_after_failures: int
    last_probe_at: datetime | None
    # Last time the overall status was online / was not.
    last_success_at: datetime | None
    last_failure_at: datetime | None
    protocol_version: int | None
    server_protocol_version: int
    # home / remote: set by the user on the 設定 page.
    network_location: str
    lan_ip: str | None
    mac_address: str | None
    tailscale_address: str | None
    # "host:port" for Remote Desktop, or null when no RDP port is set.
    rdp_address: str | None
    wol_enabled: bool
    power_control: str
    # Why sleep cannot be sent from here (not set up, no key...), or null when it can.
    sleep_problem: str | None
    # Why no power action at all can be sent (the control-channel check included).
    power_problem: str | None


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
    # percent / bytes_per_second / celsius
    unit: str
    range: str
    # Bucket width; 86400 means local calendar days (the last one is today).
    bucket_s: int
    start: datetime
    end: datetime
    points: list[MetricPointOut]


class DisksOut(BaseModel):
    device_id: int
    # When the disks were reported; null with `disks` when never reported.
    collected_at: datetime | None
    disks: list[DiskOut] | None
