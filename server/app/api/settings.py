"""Device settings for the 設定 page: list, add and edit devices.

Changes need the dashboard user and the dashboard's own request header
(require_dashboard_write). Devices are switched off with `enabled`, never
deleted here, so their history stays.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.auth import require_dashboard_write, require_user
from app.core.monitor import probe_host
from app.models import Device
from app.schemas.settings import DeviceSettingsIn, DeviceSettingsListOut, DeviceSettingsOut

router = APIRouter(prefix="/api/settings", tags=["settings"])

User = Annotated[str, Depends(require_user)]


def _out(device: Device) -> DeviceSettingsOut:
    host = probe_host(device)
    return DeviceSettingsOut(
        id=device.id,
        name=device.name,
        device_type=device.device_type,
        network_location=device.network_location,
        lan_ip=device.lan_ip,
        tailscale_address=device.tailscale_address,
        mac_address=device.mac_address,
        probe_port=device.probe_port,
        rdp_port=device.rdp_port,
        wol_enabled=device.wol_enabled,
        enabled=device.enabled,
        power_control=device.power_control,
        probe_target=f"{host}:{device.probe_port}" if host else None,
        created_at=device.created_at,
        updated_at=device.updated_at,
    )


def _apply(device: Device, data: DeviceSettingsIn) -> None:
    for field, value in data.model_dump().items():
        setattr(device, field, value)


def _name_taken() -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, "已經有同名的設備")


@router.get("/devices", response_model=DeviceSettingsListOut)
def list_device_settings(request: Request, _user: User) -> DeviceSettingsListOut:
    """Every device, disabled ones included."""
    with request.app.state.session_factory() as session:
        devices = session.scalars(select(Device).order_by(Device.name)).all()
        return DeviceSettingsListOut(devices=[_out(d) for d in devices])


@router.post(
    "/devices",
    response_model=DeviceSettingsOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_dashboard_write)],
)
def add_device(data: DeviceSettingsIn, request: Request, _user: User) -> DeviceSettingsOut:
    with request.app.state.session_factory() as session:
        device = Device()
        _apply(device, data)
        session.add(device)
        try:
            session.commit()
        except IntegrityError:
            raise _name_taken() from None
        session.refresh(device)
        return _out(device)


@router.put(
    "/devices/{device_id}",
    response_model=DeviceSettingsOut,
    dependencies=[Depends(require_dashboard_write)],
)
def update_device(
    device_id: int, data: DeviceSettingsIn, request: Request, _user: User
) -> DeviceSettingsOut:
    """Replace the editable fields. The monitor uses them from its next tick."""
    with request.app.state.session_factory() as session:
        device = session.get(Device, device_id)
        if device is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        _apply(device, data)
        try:
            session.commit()
        except IntegrityError:
            raise _name_taken() from None
        session.refresh(device)
        return _out(device)
