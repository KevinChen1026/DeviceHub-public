from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select

from app.core.auth import require_user
from app.core.monitor import probe_host
from app.core.state import LiveDevice
from app.core.status import AGENTLESS_TYPES
from app.core.timeutil import utcnow
from app.models import Device, StatusHistory
from app.schemas.device import DeviceListOut, DeviceOut, StatusChangeOut, StatusHistoryOut
from devicehub_shared import PROTOCOL_VERSION

router = APIRouter(prefix="/api", tags=["devices"])


@router.get("/devices", response_model=DeviceListOut)
def list_devices(request: Request, _user: Annotated[str, Depends(require_user)]) -> DeviceListOut:
    state = request.app.state
    now = utcnow()
    with state.session_factory() as session:
        devices = session.scalars(select(Device).where(Device.enabled).order_by(Device.name)).all()

    out: list[DeviceOut] = []
    for device in devices:
        # A device registered since the last monitor tick has no live entry yet.
        live = state.store.get(device.id) or LiveDevice()
        age = (now - live.last_seen_at).total_seconds() if live.last_seen_at else None
        metrics = live.metrics
        protocol = live.protocol_version
        out.append(
            DeviceOut(
                id=device.id,
                name=device.name,
                device_type=device.device_type,
                hostname=live.hostname or device.hostname,
                os_name=live.os_name or device.os_name,
                os_version=live.os_version or device.os_version,
                status=live.overall_status,
                status_reason=live.status_reason,
                status_since=live.status_changed_at,
                network_status=(live.network_status or "unknown") if probe_host(device) else None,
                agent_status=live.agent_status,
                expects_agent=device.device_type not in AGENTLESS_TYPES,
                last_seen_at=live.last_seen_at,
                seconds_since_seen=age,
                agent_version=live.agent_version,
                agent_needs_update=protocol is not None and protocol < PROTOCOL_VERSION,
                cpu_percent=metrics.cpu_percent if metrics else None,
                ram_used_bytes=metrics.ram_used_bytes if metrics else None,
                ram_total_bytes=metrics.ram_total_bytes if metrics else None,
            )
        )
    return DeviceListOut(server_time=now, devices=out)


@router.get("/devices/{device_id}/status-history", response_model=StatusHistoryOut)
def status_history(
    device_id: int,
    request: Request,
    _user: Annotated[str, Depends(require_user)],
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> StatusHistoryOut:
    """Status transitions of one device, newest first."""
    with request.app.state.session_factory() as session:
        if session.get(Device, device_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        rows = session.scalars(
            select(StatusHistory)
            .where(StatusHistory.device_id == device_id)
            .order_by(StatusHistory.changed_at.desc(), StatusHistory.id.desc())
            .limit(limit)
        ).all()
    return StatusHistoryOut(
        device_id=device_id,
        changes=[StatusChangeOut.model_validate(row, from_attributes=True) for row in rows],
    )
