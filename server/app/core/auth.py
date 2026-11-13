"""Authentication for agents (bearer tokens) and the dashboard user (Tailscale identity)."""

import hashlib
import logging
import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Header, HTTPException, Request, status
from sqlalchemy import select

from app.core.timeutil import utcnow
from app.models import TOKEN_TYPE_AGENT, ApiToken, Device

log = logging.getLogger(__name__)

TOKEN_PREFIX_LENGTH = 10
# Added by `tailscale serve`. The server only binds to loopback, so nothing
# except tailscaled can reach it and set this header (plan 11.2).
TAILSCALE_LOGIN_HEADER = "Tailscale-User-Login"


def generate_token() -> str:
    return "dh_" + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class AgentIdentity:
    token_id: int
    device_id: int


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def require_agent(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> AgentIdentity:
    """Resolve the calling agent from its bearer token.

    The device is taken from the token row, never from the request body.
    """
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "invalid agent token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        log.warning("agent request without bearer token from %s", _client(request))
        raise unauthorized

    with request.app.state.session_factory() as session:
        row = session.scalar(
            select(ApiToken).where(ApiToken.token_hash == hash_token(token.strip()))
        )
        now = utcnow()
        valid = (
            row is not None
            and row.token_type == TOKEN_TYPE_AGENT
            and row.device_id is not None
            and row.revoked_at is None
            and (row.expires_at is None or row.expires_at > now)
        )
        if not valid:
            log.warning("rejected agent token from %s", _client(request))
            raise unauthorized
        device = session.get(Device, row.device_id)
        if device is None or not device.enabled:
            log.warning("agent token for disabled device from %s", _client(request))
            raise HTTPException(status.HTTP_403_FORBIDDEN, "device is disabled")
        return AgentIdentity(token_id=row.id, device_id=row.device_id)


def require_user(request: Request) -> str:
    """Return the Tailscale login of the dashboard user."""
    settings = request.app.state.settings
    login = request.headers.get(TAILSCALE_LOGIN_HEADER, "").strip()

    if not login:
        if settings.dev_user:
            return settings.dev_user
        log.warning("user request without Tailscale identity from %s", _client(request))
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Tailscale identity required")

    # An empty allow-list denies everyone: being on the tailnet is not enough.
    if login.lower() not in settings.allowed_user_set:
        log.warning("user %r is not in DEVICEHUB_ALLOWED_USERS", login)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "user is not allowed")
    return login
