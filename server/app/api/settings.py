"""設定 page: devices (list, add, edit, delete), agent tokens (list, issue, revoke,
remove), the audit trail of those changes, and database backups.

Changes need the dashboard user and the dashboard's own request header
(require_dashboard_write). Switching a device off with `enabled` keeps its
history; deleting it removes the history and tokens too. Every change is
written to audit_log in the same transaction, which outlives what it names.
"""

from contextlib import suppress
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core.audit import record
from app.core.auth import (
    agent_refusal,
    new_agent_token,
    require_dashboard_write,
    require_user,
    revoke_token_row,
    takes_agent,
)
from app.core.monitor import probe_target
from app.core.names import clashing_name
from app.core.taskguard import action_label
from app.core.timeutil import utcnow
from app.models import (
    ACTION_SHUTDOWN,
    ACTION_SLEEP,
    ACTIVE_TASK_STATUSES,
    AUDIT_DEVICE_ADDED,
    AUDIT_DEVICE_DELETED,
    AUDIT_DEVICE_UPDATED,
    AUDIT_TOKEN_ISSUED,
    AUDIT_TOKEN_REMOVED,
    AUDIT_TOKEN_REVOKED,
    BACKUP_MANUAL,
    ApiToken,
    AuditLog,
    Device,
    Task,
)
from app.schemas.ids import INT64_MAX, RowId
from app.schemas.settings import (
    AuditListOut,
    BackupRunOut,
    BackupStatusOut,
    DeviceSettingsIn,
    DeviceSettingsListOut,
    DeviceSettingsOut,
    DeviceSettingsReplace,
    IssuedTokenOut,
    TokenListOut,
    TokenOut,
    TokensRemovedOut,
    name_key,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])

User = Annotated[str, Depends(require_user)]

# Field names as the audit trail shows them. Values are never written to it.
_FIELD_LABEL = {
    "name": "名稱",
    "device_type": "類型",
    "network_location": "網路位置",
    "lan_ip": "區網 IP",
    "tailscale_address": "Tailscale 位址",
    "mac_address": "MAC 位址",
    "wol_broadcast": "WOL 廣播位址",
    "probe_port": "探測埠",
    "rdp_port": "RDP 埠",
    "wol_enabled": "允許 WOL",
    "enabled": "納入監控",
    "is_server": "DeviceHub 伺服器",
    "power_control": "電源控制",
    "ssh_user": "SSH 使用者",
}

# What a running sleep or shutdown took from the device when it started: whether
# it may be sent at all, where to, and how its going offline is seen.
_POWER_FIELDS = (
    "enabled",
    "is_server",
    "network_location",
    "lan_ip",
    "tailscale_address",
    "probe_port",
    "power_control",
    "ssh_user",
)

# The partial unique index on devices.is_server (models/device.py).
_SERVER_INDEX_COLUMN = "devices.is_server"


def _out(device: Device) -> DeviceSettingsOut:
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
        is_server=device.is_server,
        takes_agent_token=takes_agent(device),
        power_control=device.power_control,
        ssh_user=device.ssh_user,
        probe_target=probe_target(device),
        created_at=device.created_at,
        updated_at=device.updated_at,
    )


def _apply(device: Device, data: DeviceSettingsIn) -> None:
    for field, value in data.model_dump().items():
        setattr(device, field, value)


def _server_taken(other_name: str | None = None) -> HTTPException:
    which = f"「{other_name}」" if other_name else "另一台設備"
    return HTTPException(
        status.HTTP_409_CONFLICT,
        f"{which}已經設為 DeviceHub 伺服器，全系統只能有一台。請先編輯那台設備，取消勾選"
        "「這台是 DeviceHub 伺服器」，再回來設定這台。",
    )


def _check_single_server(session, data: DeviceSettingsIn, device_id: int | None) -> None:
    if not data.is_server:
        return
    query = select(Device.name).where(Device.is_server)
    if device_id is not None:
        query = query.where(Device.id != device_id)
    other = session.scalar(query)
    if other is not None:
        raise _server_taken(other)


def _check_name(session, name: str, device: Device | None) -> None:
    """Refuse adding a device, or renaming one, to a name another device has in
    any case. A device keeping its name (case aside) is not checked, so one
    that already clashes from before this rule can still be edited."""
    if device is not None and name_key(device.name) == name_key(name):
        return
    other = clashing_name(session, name, device.id if device is not None else None)
    if other is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"已經有同名的設備「{other}」（名稱不分大小寫）"
        )


def _conflict(error: IntegrityError) -> HTTPException:
    """Which unique rule a failed commit broke: one server, or unique names."""
    if _SERVER_INDEX_COLUMN in str(error.orig):
        # Two requests ticked the box at the same moment; the index caught it.
        return _server_taken()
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
def add_device(data: DeviceSettingsIn, request: Request, user: User) -> DeviceSettingsOut:
    with request.app.state.session_factory() as session:
        _check_name(session, data.name, None)
        _check_single_server(session, data, None)
        device = Device()
        _apply(device, data)
        session.add(device)
        detail = f"{data.device_type}, {data.network_location}"
        if data.is_server:
            detail += ", DeviceHub 伺服器"
        record(session, user, AUDIT_DEVICE_ADDED, data.name, detail)
        try:
            session.commit()
        except IntegrityError as error:
            raise _conflict(error) from None
        session.refresh(device)
        return _out(device)


@router.put(
    "/devices/{device_id}",
    response_model=DeviceSettingsOut,
    dependencies=[Depends(require_dashboard_write)],
)
def update_device(
    device_id: RowId, data: DeviceSettingsReplace, request: Request, user: User
) -> DeviceSettingsOut:
    """Replace the editable fields; the body must have every one of them (422
    naming each missing field otherwise). The monitor uses them from its next
    tick.

    409 for a change to where or how the server reaches the device while a
    sleep or shutdown of it runs (see _refuse_while_powering). Under
    TaskGuard.lock, which a task holds from reading the device to committing
    itself: either the task exists when this looks, or it starts with the new
    settings.
    """
    guard = request.app.state.taskguard
    with guard.lock, request.app.state.session_factory() as session:
        device = session.get(Device, device_id)
        if device is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        _refuse_while_powering(guard, session, device, data)
        _check_name(session, data.name, device)
        _check_single_server(session, data, device_id)
        old_name = device.name
        was_enabled = device.enabled
        changed = [
            _FIELD_LABEL[field]
            for field, value in data.model_dump().items()
            if getattr(device, field) != value
        ]
        _apply(device, data)
        if changed:
            detail = "、".join(changed)
            if old_name != data.name:
                detail += f"（原名稱 {old_name}）"
            record(session, user, AUDIT_DEVICE_UPDATED, data.name, detail)
        try:
            session.commit()
        except IntegrityError as error:
            raise _conflict(error) from None
        session.refresh(device)
        out = _out(device)
    if changed:
        # A monitor tick or self-report that read the old settings skips the
        # device once (e.g. no longer the server: no self-report lands after this).
        request.app.state.store.note_switch(device_id)
    _monitoring_switched(request.app.state, device_id, was_enabled, data.enabled)
    return out


def _refuse_while_powering(guard, session, device: Device, data: DeviceSettingsIn) -> None:
    """409 when `data` changes a field a running sleep or shutdown of the device
    depends on. Such a task keeps the target it started with (core/power.py), so
    the change would not reach it, and a cancel would follow the old settings
    while the page shows the new ones."""
    if all(getattr(device, field) == getattr(data, field) for field in _POWER_FIELDS):
        return
    # One whose result could not be recorded would otherwise hold this until its deadline.
    if guard.close_abandoned(session, device.id):
        session.commit()
    task = guard.active(session, device.id)
    if task is not None and task.action in (ACTION_SLEEP, ACTION_SHUTDOWN):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"這台設備正在{action_label(task.action)}，等它結束再修改網路位置、位址、探測埠、"
            "電源控制或監控設定",
        )


def _monitoring_switched(state, device_id: int, was_enabled: bool, enabled: bool) -> None:
    """Apply a change of `enabled` to the live status now, not on the next tick."""
    store = state.store
    if was_enabled and not enabled:
        if store.mark_disabled([device_id], utcnow()):
            # A status change is written right away (plan 4.4). If that fails
            # the store keeps it for the next flush.
            with suppress(Exception):
                store.flush(state.session_factory)
    elif enabled and not was_enabled:
        store.mark_enabled(device_id)


@router.delete(
    "/devices/{device_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_dashboard_write)],
)
def delete_device(
    device_id: RowId,
    request: Request,
    user: User,
    confirm_name: Annotated[str, Query(description="the device's name, to confirm")] = "",
) -> None:
    """Delete a device with its history, tasks and tokens. Cannot be undone.

    The name has to be passed back, so a script cannot delete by id alone.

    Takes TaskGuard.lock, which every task creator holds from looking for the
    device to committing the task. Either the task is already there when this
    looks (409, the device stays) or the device is already gone when the task
    is created (404, nothing is sent). Without it a wake or power request could
    hit the foreign key of a device deleted a moment before (500), or be sent
    to one that was deleted a moment after.
    """
    with request.app.state.taskguard.lock, request.app.state.session_factory() as session:
        device = session.get(Device, device_id)
        if device is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        if confirm_name != device.name:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "設備名稱不符，沒有刪除")
        # A wake whose result could not be recorded would otherwise block this forever.
        if request.app.state.wake.close_abandoned(session, device_id):
            session.commit()
        running = session.scalar(
            select(func.count())
            .select_from(Task)
            .where(Task.device_id == device_id, Task.status.in_(ACTIVE_TASK_STATUSES))
        )
        if running:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "這台設備還有進行中的任務，等它結束再刪除"
            )
        token_ids = list(
            session.scalars(select(ApiToken.id).where(ApiToken.device_id == device_id))
        )
        detail = f"連同 {len(token_ids)} 個 Token 與所有歷史資料"
        record(session, user, AUDIT_DEVICE_DELETED, device.name, detail)
        # The database removes its history, tasks and tokens (ON DELETE CASCADE).
        session.delete(device)
        session.commit()
    request.app.state.store.forget(device_id, token_ids)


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


def _subject(token: ApiToken, names: dict[int, str]) -> str:
    """What the audit trail calls the token: its device, else its own name."""
    return names.get(token.device_id, token.name)


@router.get("/tokens", response_model=TokenListOut)
def list_tokens(request: Request, _user: User) -> TokenListOut:
    """All tokens, newest first; revoked ones stay listed until removed."""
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
def issue_agent_token(device_id: RowId, request: Request, user: User) -> IssuedTokenOut:
    """A new agent token for the device. Older tokens keep working until revoked,
    so the agent can be switched over before the old one is turned off."""
    with request.app.state.session_factory() as session:
        device = session.get(Device, device_id)
        if device is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        refusal = agent_refusal(device)
        if refusal:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, refusal)
        row, token = new_agent_token(device)
        session.add(row)
        record(session, user, AUDIT_TOKEN_ISSUED, device.name, f"{row.token_prefix}…")
        session.commit()
        session.refresh(row)
        return IssuedTokenOut(token=token, info=_token_out(row, {device.id: device.name}, {}))


@router.post(
    "/tokens/{token_id}/revoke",
    response_model=TokenOut,
    dependencies=[Depends(require_dashboard_write)],
)
def revoke_token(token_id: RowId, request: Request, user: User) -> TokenOut:
    """Stop accepting a token at once. Revoking twice keeps the first time, and
    only the request that revoked it is in the audit trail."""
    store = request.app.state.store
    with request.app.state.session_factory() as session:
        token = session.get(ApiToken, token_id)
        if token is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "token not found")
        names = _device_names(session)
        revoked = revoke_token_row(session, token_id, store.token_last_used().get(token_id))
        if revoked:
            record(
                session, user, AUDIT_TOKEN_REVOKED, _subject(token, names), f"{token.token_prefix}…"
            )
        session.commit()
        session.refresh(token)
        out = _token_out(token, names, store.token_last_used())
    if revoked:
        # Its last use is in the database now; no later flush needs it.
        store.forget_token(token_id)
    return out


def _removal_detail(token: ApiToken) -> str:
    why = "已撤銷" if token.revoked_at else "從未使用"
    return f"{token.token_prefix}…（{why}）"


@router.delete(
    "/tokens/{token_id}",
    response_model=TokensRemovedOut,
    dependencies=[Depends(require_dashboard_write)],
)
def remove_token(token_id: RowId, request: Request, user: User) -> TokensRemovedOut:
    """Delete a token from the list. Only one that is revoked or was never used:
    a valid token that an agent has used has to be revoked first."""
    used = request.app.state.store.token_last_used()
    with request.app.state.session_factory() as session:
        token = session.get(ApiToken, token_id)
        if token is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "token not found")
        in_use = token.revoked_at is None and (used.get(token.id) or token.last_used_at)
        if in_use:
            raise HTTPException(status.HTTP_409_CONFLICT, "這個 Token 還有效而且用過，請先撤銷")
        subject = _subject(token, _device_names(session))
        record(session, user, AUDIT_TOKEN_REMOVED, subject, _removal_detail(token))
        session.delete(token)
        session.commit()
    request.app.state.store.forget_token(token_id)
    return TokensRemovedOut(removed=1)


@router.post(
    "/tokens/remove-revoked",
    response_model=TokensRemovedOut,
    dependencies=[Depends(require_dashboard_write)],
)
def remove_revoked_tokens(request: Request, user: User) -> TokensRemovedOut:
    """Delete every revoked token from the list."""
    with request.app.state.session_factory() as session:
        tokens = session.scalars(select(ApiToken).where(ApiToken.revoked_at.is_not(None))).all()
        names = _device_names(session)
        ids = [t.id for t in tokens]
        for token in tokens:
            record(
                session, user, AUDIT_TOKEN_REMOVED, _subject(token, names), _removal_detail(token)
            )
            session.delete(token)
        session.commit()
    for token_id in ids:
        request.app.state.store.forget_token(token_id)
    return TokensRemovedOut(removed=len(ids))


# ---------- audit trail ----------


AUDIT_PAGE_MAX = 500


@router.get("/audit", response_model=AuditListOut)
def list_audit(
    request: Request,
    _user: User,
    limit: Annotated[int, Query(ge=1, le=AUDIT_PAGE_MAX)] = 100,
    before: Annotated[
        int | None, Query(ge=1, le=INT64_MAX, description="next_before of the previous page")
    ] = None,
) -> AuditListOut:
    """Newest first, one page at a time.

    Ordered by (occurred_at, id), both descending. `before` is an entry id,
    normally the previous page's `next_before`: the page starts right after
    that entry in this order. Keyset paging, so entries added meanwhile do not
    shift later pages. `next_before` is null on the last page.
    """
    newest_first = (AuditLog.occurred_at.desc(), AuditLog.id.desc())
    with request.app.state.session_factory() as session:
        query = select(AuditLog)
        if before is not None:
            cursor = session.get(AuditLog, before)
            if cursor is None:
                # Removed by the retention cleanup since the page was loaded.
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, "找不到這筆操作紀錄，請重新載入頁面"
                )
            query = query.where(
                or_(
                    AuditLog.occurred_at < cursor.occurred_at,
                    and_(AuditLog.occurred_at == cursor.occurred_at, AuditLog.id < cursor.id),
                )
            )
        rows = list(session.scalars(query.order_by(*newest_first).limit(limit + 1)))
        has_more = len(rows) > limit
        entries = rows[:limit]
        return AuditListOut(
            entries=entries,
            has_more=has_more,
            next_before=entries[-1].id if has_more else None,
        )


# ---------- backups ----------


@router.get("/backups", response_model=BackupStatusOut)
def backup_status(request: Request, _user: User) -> BackupStatusOut:
    """The latest backup, the local backup files, and whether to worry."""
    return BackupStatusOut.model_validate(request.app.state.backups.status())


@router.post(
    "/backups",
    response_model=BackupRunOut,
    dependencies=[Depends(require_dashboard_write)],
)
def backup_now(request: Request, user: User) -> BackupRunOut:
    """Make a backup now and answer when it is done (立即備份).

    A backup that fails is still an answer, with status "failed". While another
    backup is running this waits for it and returns that one; the audit entry
    is written with the backup this request started, so there is none then.
    """
    backup, started = request.app.state.backups.run(BACKUP_MANUAL, user)
    if backup is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "備份沒有完成，請再試一次")
    return BackupRunOut(backup=backup, started=started)
