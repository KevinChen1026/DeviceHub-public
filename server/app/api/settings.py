"""設定 page: devices (list, add, edit) and agent tokens (list, issue, revoke).

Changes need the dashboard user and the dashboard's own request header
(require_dashboard_write). Devices are switched off with `enabled`, never
deleted here, so their history stays.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.auth import new_agent_token, require_dashboard_write, require_user
from app.core.monitor import probe_host
from app.core.status import AGENTLESS_TYPES
from app.core.timeutil import utcnow
from app.models import ApiToken, Device
from app.schemas.settings import (
    DeviceSettingsIn,
    DeviceSettingsListOut,
    DeviceSettingsOut,
    IssuedTokenOut,
    TokenListOut,
    TokenOut,
)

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
        wol_broadcast=device.wol_broadcast,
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


# ---------- tokens ----------


def _token_out(token: ApiToken, names: dict[int, str], used: dict[int, object]) -> TokenOut:
    # The store holds uses newer than the last flush to the database.
    last_used = used.get(token.id) or token.last_used_at
    return TokenOut(
        id=token.id,
        token_type=token.token_type,
        name=token.name,
        device_id=token.device_id,
        device_name=names.get(token.device_id) if token.device_id else None,
        token_prefix=token.token_prefix,
        created_at=token.created_at,
        last_used_at=last_used,
        expires_at=token.expires_at,
        revoked_at=token.revoked_at,
    )


def _device_names(session) -> dict[int, str]:
    return dict(session.execute(select(Device.id, Device.name)).all())


@router.get("/tokens", response_model=TokenListOut)
def list_tokens(request: Request, _user: User) -> TokenListOut:
    """All tokens, newest first; revoked ones stay listed for reference."""
    used = request.app.state.store.token_last_used()
    with request.app.state.session_factory() as session:
        tokens = session.scalars(select(ApiToken).order_by(ApiToken.id.desc())).all()
        names = _device_names(session)
        return TokenListOut(tokens=[_token_out(t, names, used) for t in tokens])


@router.post(
    "/devices/{device_id}/tokens",
    response_model=IssuedTokenOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_dashboard_write)],
)
def issue_agent_token(device_id: int, request: Request, _user: User) -> IssuedTokenOut:
    """A new agent token for the device. Older tokens keep working until revoked,
    so the agent can be switched over before the old one is turned off."""
    with request.app.state.session_factory() as session:
        device = session.get(Device, device_id)
        if device is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        if device.device_type in AGENTLESS_TYPES:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "這類設備不使用 Agent")
        row, token = new_agent_token(device)
        session.add(row)
        session.commit()
        session.refresh(row)
        return IssuedTokenOut(token=token, info=_token_out(row, {device.id: device.name}, {}))


@router.post(
    "/tokens/{token_id}/revoke",
    response_model=TokenOut,
    dependencies=[Depends(require_dashboard_write)],
)
def revoke_token(token_id: int, request: Request, _user: User) -> TokenOut:
    """Stop accepting a token at once. Revoking twice keeps the first time."""
    with request.app.state.session_factory() as session:
        token = session.get(ApiToken, token_id)
        if token is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "token not found")
        if token.revoked_at is None:
            token.revoked_at = utcnow()
            session.commit()
            session.refresh(token)
        return _token_out(token, _device_names(session), {})
