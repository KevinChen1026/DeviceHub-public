from contextlib import suppress
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import update

from app.core.audit import record
from app.core.auth import AgentIdentity, require_agent, require_agent_token
from app.core.timeutil import utcnow
from app.models import AUDIT_TOKEN_REVOKED, ApiToken, Device
from devicehub_shared import (
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    Heartbeat,
    HeartbeatResponse,
)

router = APIRouter(prefix="/api/agent", tags=["agent"])


@router.post("/heartbeat", response_model=HeartbeatResponse)
def heartbeat(
    payload: Heartbeat,
    request: Request,
    agent: Annotated[AgentIdentity, Depends(require_agent)],
) -> HeartbeatResponse:
    if payload.protocol_version not in SUPPORTED_PROTOCOL_VERSIONS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"unsupported protocol version {payload.protocol_version}; "
            f"supported: {sorted(SUPPORTED_PROTOCOL_VERSIONS)}",
        )
    now = utcnow()
    state = request.app.state
    if state.store.record_heartbeat(agent.device_id, agent.token_id, payload, now):
        # A status change is written right away (plan 4.4). If the write fails the
        # store keeps it for the next flush, so the heartbeat still succeeds.
        with suppress(Exception):
            state.store.flush(state.session_factory)
    # `tasks` stays empty until the pull-model task queue exists (plan 8.4).
    return HeartbeatResponse(server_time=now, protocol_version=PROTOCOL_VERSION)


@router.post("/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_own_token(
    request: Request, agent: Annotated[AgentIdentity, Depends(require_agent_token)]
) -> None:
    """Revoke the token this request was sent with, and nothing else.

    The installer calls it when the agent is uninstalled. Accepted for a
    disabled device too (require_agent_token). Afterwards the token gets 401
    everywhere, this endpoint included.
    """
    state = request.app.state
    with state.session_factory() as session:
        # Conditional, so two calls at once revoke (and record) it only once.
        # Revoked or deleted since the check above: nothing left to do.
        revoked = session.execute(
            update(ApiToken)
            .where(ApiToken.id == agent.token_id, ApiToken.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        ).rowcount
        if revoked:
            token = session.get(ApiToken, agent.token_id)
            device = session.get(Device, agent.device_id)
            name = device.name if device is not None else token.name
            record(
                session,
                f"agent:{name}",
                AUDIT_TOKEN_REVOKED,
                name,
                f"{token.token_prefix}…（Agent 自行撤銷）",
            )
            session.commit()
    state.store.forget_token(agent.token_id)


@router.get("/whoami")
def whoami(
    request: Request, agent: Annotated[AgentIdentity, Depends(require_agent)]
) -> dict[str, object]:
    """Which device a token belongs to. The installer calls this to check the
    server URL and token before installing anything; it records no heartbeat."""
    with request.app.state.session_factory() as session:
        device = session.get(Device, agent.device_id)
        if device is None:
            # Deleted between the token check and here; the token went with it.
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "invalid agent token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        info = {
            "device_id": device.id,
            "device_name": device.name,
            "device_type": device.device_type,
            "network_location": device.network_location,
            "protocol_version": PROTOCOL_VERSION,
        }
    # The installer polls this to see the new agent's first heartbeat arrive.
    live = request.app.state.store.get(agent.device_id)
    seen = live.last_seen_at if live else None
    info["last_seen_at"] = seen.isoformat() if seen else None
    info["seconds_since_seen"] = (utcnow() - seen).total_seconds() if seen else None
    return info
