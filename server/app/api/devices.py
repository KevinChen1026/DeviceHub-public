from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from app.core.auth import require_user
from app.core.timeutil import utcnow
from app.models import Device
from app.schemas.device import DeviceListOut, DeviceOut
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
        live = state.store.get(device.id)
        last_seen = live.last_seen_at if live else None
        age = (now - last_seen).total_seconds() if last_seen else None
        if age is None:
            agent_status = "unknown"
        elif age <= state.settings.agent_timeout_s:
            agent_status = "ok"
        else:
            agent_status = "timeout"
        metrics = live.metrics if live else None
        protocol = live.protocol_version if live else None
        out.append(
            DeviceOut(
                id=device.id,
                name=device.name,
                device_type=device.device_type,
                hostname=(live.hostname if live else None) or device.hostname,
                os_name=(live.os_name if live else None) or device.os_name,
                os_version=(live.os_version if live else None) or device.os_version,
                agent_status=agent_status,
                last_seen_at=last_seen,
                seconds_since_seen=age,
                agent_version=live.agent_version if live else None,
                agent_needs_update=protocol is not None and protocol < PROTOCOL_VERSION,
                cpu_percent=metrics.cpu_percent if metrics else None,
                ram_used_bytes=metrics.ram_used_bytes if metrics else None,
                ram_total_bytes=metrics.ram_total_bytes if metrics else None,
            )
        )
    return DeviceListOut(server_time=now, devices=out)
