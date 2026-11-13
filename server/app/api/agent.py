from contextlib import suppress
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.core.auth import AgentIdentity, require_agent
from app.core.timeutil import utcnow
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
