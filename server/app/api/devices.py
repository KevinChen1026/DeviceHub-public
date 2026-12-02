from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select

from app.core import status as st
from app.core.auth import require_user
from app.core.history import latest_disks, metric_series
from app.core.monitor import expects_agent, host_port, probe_host, probe_target
from app.core.power import power_problem, sleep_problem
from app.core.state import LiveDevice
from app.core.timeutil import utcnow
from app.models import Device, StatusHistory
from app.schemas.device import (
    DeviceDetailOut,
    DeviceListOut,
    DeviceOut,
    DiskOut,
    DisksOut,
    MetricPointOut,
    MetricSeriesOut,
    StatusChangeOut,
    StatusHistoryOut,
)
from app.schemas.ids import RowId
from devicehub_shared import PROTOCOL_VERSION

router = APIRouter(prefix="/api", tags=["devices"])

# Changes a status-history request with `since` returns at most. A laptop that
# sleeps and wakes ten times a day has about 7,300 in a year.
SINCE_MAX_CHANGES = 10_000


def _require_device(session, device_id: int) -> Device:
    device = session.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
    return device


def _known_disks(state, session, device_id: int) -> tuple[datetime | None, list[dict] | None]:
    """Latest disk report: from the store, else (after a restart) from the database."""
    live = state.store.get(device_id)
    if live is not None and live.disks is not None:
        return live.disks_at, [d.model_dump() for d in live.disks]
    stored = latest_disks(session, device_id)
    return stored if stored else (None, None)


def _system_disk(disks: list[dict] | None) -> DiskOut | None:
    """The disk the OS runs from: C: on Windows, / elsewhere, else the first one."""
    if not disks:
        return None
    for disk in disks:
        if disk["mount"].rstrip("\\/").upper() == "C:" or disk["mount"] == "/":
            return DiskOut(**disk)
    return DiskOut(**disks[0])


def _device_fields(state, session, device: Device, now: datetime) -> dict:
    """Fields shared by the list and the detail view."""
    # A device registered since the last monitor tick has no live entry yet.
    live = state.store.shown(device.id, now, state.settings.agent_timeout_s) or LiveDevice()
    if not device.enabled:
        # Not monitored: whatever was last measured is no verdict. The monitor
        # records the change on its next tick; this covers the moments before.
        live.overall_status, live.status_reason = st.UNKNOWN, st.REASON_DISABLED
        live.agent_status, live.network_status, live.metrics = st.AGENT_UNKNOWN, None, None
    age = (now - live.last_seen_at).total_seconds() if live.last_seen_at else None
    metrics = live.metrics
    protocol = live.protocol_version
    _, disks = _known_disks(state, session, device.id)
    return {
        "id": device.id,
        "name": device.name,
        "device_type": device.device_type,
        "hostname": live.hostname or device.hostname,
        "os_name": live.os_name or device.os_name,
        "os_version": live.os_version or device.os_version,
        "status": live.overall_status,
        "status_reason": live.status_reason,
        "status_since": live.status_changed_at,
        "network_status": (live.network_status or "unknown") if probe_host(device) else None,
        "agent_status": live.agent_status,
        "expects_agent": expects_agent(device),
        "is_server": device.is_server,
        "last_seen_at": live.last_seen_at,
        "seconds_since_seen": age,
        "agent_version": live.agent_version,
        "agent_needs_update": protocol is not None and protocol < PROTOCOL_VERSION,
        "cpu_percent": metrics.cpu_percent if metrics else None,
        "ram_used_bytes": metrics.ram_used_bytes if metrics else None,
        "ram_total_bytes": metrics.ram_total_bytes if metrics else None,
        "net_rx_bps": metrics.net_rx_bps if metrics else None,
        "net_tx_bps": metrics.net_tx_bps if metrics else None,
        "cpu_temp_c": metrics.cpu_temp_c if metrics else None,
        "disk_write_bps": metrics.disk_write_bps if metrics else None,
        "system_disk": _system_disk(disks),
    }


@router.get("/devices", response_model=DeviceListOut)
def list_devices(request: Request, _user: Annotated[str, Depends(require_user)]) -> DeviceListOut:
    state = request.app.state
    now = utcnow()
    with state.session_factory() as session:
        devices = session.scalars(select(Device).where(Device.enabled).order_by(Device.name)).all()
        out = [DeviceOut(**_device_fields(state, session, device, now)) for device in devices]
    return DeviceListOut(server_time=now, devices=out)


@router.get("/devices/{device_id}", response_model=DeviceDetailOut)
def device_detail(
    device_id: RowId, request: Request, _user: Annotated[str, Depends(require_user)]
) -> DeviceDetailOut:
    state = request.app.state
    now = utcnow()
    with state.session_factory() as session:
        device = _require_device(session, device_id)
        fields = _device_fields(state, session, device, now)
    live = state.store.get(device_id) or LiveDevice()
    rdp_host = device.tailscale_address or device.lan_ip
    return DeviceDetailOut(
        **fields,
        probe_target=probe_target(device),
        consecutive_failures=live.consecutive_failures,
        offline_after_failures=state.settings.offline_after_failures,
        last_probe_at=live.last_probe_at,
        last_success_at=live.last_success_at,
        last_failure_at=live.last_failure_at,
        protocol_version=live.protocol_version,
        server_protocol_version=PROTOCOL_VERSION,
        network_location=device.network_location,
        lan_ip=device.lan_ip,
        mac_address=device.mac_address,
        tailscale_address=device.tailscale_address,
        rdp_address=host_port(rdp_host, device.rdp_port) if rdp_host and device.rdp_port else None,
        wol_enabled=device.wol_enabled,
        power_control=device.power_control,
        sleep_problem=sleep_problem(device, state.settings),
        power_problem=power_problem(device, state.settings),
    )


@router.get("/devices/{device_id}/status-history", response_model=StatusHistoryOut)
def status_history(
    device_id: RowId,
    request: Request,
    _user: Annotated[str, Depends(require_user)],
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    since: Annotated[
        datetime | None,
        Query(description="every change after this time, and the last one before it"),
    ] = None,
) -> StatusHistoryOut:
    """Status transitions of one device, newest first.

    A change where only the reason changed has from_status == to_status.

    Without `since`: the newest `limit` changes. With it (a chart's start):
    every change after it, up to SINCE_MAX_CHANGES, plus the last change at or
    before it, whose to_status is the status the device had at `since`. A
    chart can then shade its whole range correctly, however many changes there
    were; `limit` does not apply.
    """
    order = (StatusHistory.changed_at.desc(), StatusHistory.id.desc())
    with request.app.state.session_factory() as session:
        if session.get(Device, device_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        mine = select(StatusHistory).where(StatusHistory.device_id == device_id)
        if since is None:
            rows = session.scalars(mine.order_by(*order).limit(limit)).all()
        else:
            if since.tzinfo is None:
                since = since.replace(tzinfo=UTC)
            rows = session.scalars(
                mine.where(StatusHistory.changed_at > since)
                .order_by(*order)
                .limit(SINCE_MAX_CHANGES)
            ).all()
            before = session.scalars(
                mine.where(StatusHistory.changed_at <= since).order_by(*order).limit(1)
            ).first()
            if before is not None:
                rows = [*rows, before]
    return StatusHistoryOut(
        device_id=device_id,
        changes=[StatusChangeOut.model_validate(row, from_attributes=True) for row in rows],
    )


@router.get("/devices/{device_id}/metrics", response_model=MetricSeriesOut)
def metrics_history(
    device_id: RowId,
    request: Request,
    _user: Annotated[str, Depends(require_user)],
    metric: Literal["cpu", "ram", "net_rx", "net_tx", "cpu_temp", "disk_write"] = "cpu",
    range: Literal["1h", "24h", "7d", "30d", "90d", "1y"] = "24h",  # noqa: A002 - public query name
) -> MetricSeriesOut:
    """One metric over time, in fixed buckets; empty buckets are null, not zero."""
    with request.app.state.session_factory() as session:
        _require_device(session, device_id)
        series = metric_series(
            session, device_id, metric, range, utcnow(), request.app.state.settings.tz
        )
    return MetricSeriesOut(
        device_id=device_id,
        metric=metric,
        unit=series.unit,
        range=range,
        bucket_s=series.bucket_s,
        start=series.start,
        end=series.end,
        points=[MetricPointOut(**asdict(point)) for point in series.points],
    )


@router.get("/devices/{device_id}/disks", response_model=DisksOut)
def disks(
    device_id: RowId, request: Request, _user: Annotated[str, Depends(require_user)]
) -> DisksOut:
    """Latest disk usage the agent reported."""
    with request.app.state.session_factory() as session:
        _require_device(session, device_id)
        at, reported = _known_disks(request.app.state, session, device_id)
    return DisksOut(
        device_id=device_id,
        collected_at=at,
        disks=None if reported is None else [DiskOut(**d) for d in reported],
    )
