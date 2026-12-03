"""Authentication for agents (bearer tokens) and the dashboard user (Tailscale identity)."""

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Header, HTTPException, Request, status
from sqlalchemy import or_, select, update

from app.core.status import AGENTLESS_TYPES
from app.core.timeutil import utcnow
from app.models import TOKEN_TYPE_AGENT, ApiToken, Device

log = logging.getLogger(__name__)

TOKEN_PREFIX_LENGTH = 10
# Added by `tailscale serve`. The server only binds to loopback, so nothing
# except tailscaled can reach it and set this header (plan 11.2).
TAILSCALE_LOGIN_HEADER = "Tailscale-User-Login"


TOKEN_NAME_MAX = 64  # ApiToken.name


def generate_token() -> str:
    return "dh_" + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_agent_token(device: Device) -> tuple[ApiToken, str]:
    """A fresh agent token row for `device` and the plain token.

    The plain token is returned once to show the user; only its hash is kept.
    """
    token = generate_token()
    row = ApiToken(
        token_type=TOKEN_TYPE_AGENT,
        device_id=device.id,
        # Device names go up to 64 characters; the column holds 64.
        name=f"agent:{device.name}"[:TOKEN_NAME_MAX],
        token_hash=hash_token(token),
        token_prefix=token[:TOKEN_PREFIX_LENGTH],
    )
    return row, token


def agent_refusal(device: Device) -> str | None:
    """Why no agent may report for this device, or None when one may.

    The one rule for agents: not the server itself (the server process
    collects about its own machine, plan 10.2) and not agentless types such as
    a NAS. It decides who is issued an agent token (設定 page, devicehub-admin),
    whose token is accepted (require_agent), and, with the server's own
    reports added, whose reports the monitor waits for (monitor.expects_agent).
    The message is shown to the user.
    """
    if device.is_server:
        return "這台是 DeviceHub 伺服器，由伺服器自己採集，不需要 Agent Token"
    if device.device_type in AGENTLESS_TYPES:
        return "這類設備不使用 Agent"
    return None


def takes_agent(device: Device) -> bool:
    """Whether an agent may report for this device (see agent_refusal)."""
    return agent_refusal(device) is None


def revoke_token_row(session, token_id: int, last_used: datetime | None) -> bool:
    """Revoke a token unless it already is. Returns whether this call did.

    Conditional, so of two requests at once only one revokes it (and records
    that in the audit trail). `last_used` is its use still held in memory
    (StateStore.token_last_used), which goes into the row with it, so the store
    can forget the token afterwards. The caller commits.
    """
    revoked = session.execute(
        update(ApiToken)
        .where(ApiToken.id == token_id, ApiToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    ).rowcount
    if revoked and last_used is not None:
        session.execute(
            update(ApiToken)
            .where(
                ApiToken.id == token_id,
                or_(ApiToken.last_used_at.is_(None), ApiToken.last_used_at < last_used),
            )
            .values(last_used_at=last_used)
        )
    return bool(revoked)


@dataclass(frozen=True)
class AgentIdentity:
    token_id: int
    device_id: int


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _unauthorized() -> HTTPException:
    # The Windows setup program looks for this exact text to tell "token no
    # longer valid" from a 401 by a proxy in between (deploy/windows/setup/Core.cs
    # RevokeAsync). tests/test_agent_revoke.py pins it.
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "invalid agent token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _valid_agent_token(session, request: Request, authorization: str | None) -> ApiToken:
    """The agent token row for the bearer token, or 401: unknown, revoked,
    expired, not an agent token, or no token at all."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        log.warning("agent request without bearer token from %s", _client(request))
        raise _unauthorized()
    row = session.scalar(select(ApiToken).where(ApiToken.token_hash == hash_token(token.strip())))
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
        raise _unauthorized()
    return row


def require_agent_token(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> AgentIdentity:
    """Any valid agent token, whatever the state of its device.

    Only for POST /api/agent/revoke: giving up its own token is always safe,
    so an agent being uninstalled from a disabled device, or from one changed
    to the server or an agentless type, may still do it. Everything else
    takes require_agent.
    """
    with request.app.state.session_factory() as session:
        row = _valid_agent_token(session, request, authorization)
        return AgentIdentity(token_id=row.id, device_id=row.device_id)


def require_agent(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> AgentIdentity:
    """Resolve the calling agent from its bearer token.

    The device is taken from the token row, never from the request body.
    """
    with request.app.state.session_factory() as session:
        row = _valid_agent_token(session, request, authorization)
        device = session.get(Device, row.device_id)
        if device is None or not device.enabled:
            log.warning("agent token for disabled device from %s", _client(request))
            raise HTTPException(status.HTTP_403_FORBIDDEN, "device is disabled")
        if not takes_agent(device):
            # Its token is from before the device was changed to the server or
            # to an agentless type: accepting it would mix a second source of
            # readings into this device's history.
            log.warning(
                "agent token %s… for device %d (%s), which has no agent, from %s",
                row.token_prefix,
                device.id,
                "DeviceHub server" if device.is_server else device.device_type,
                _client(request),
            )
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "this device does not use an agent (it is the DeviceHub server or an "
                "agentless type); revoke this token",
            )
        return AgentIdentity(token_id=row.id, device_id=row.device_id)


# Headers a reverse proxy adds. `tailscale serve` sets X-Forwarded-For and,
# for a tagged node, Tailscale-* headers without a user login.
_PROXY_HEADER_PREFIXES = ("x-forwarded-", "tailscale-")
_PROXY_HEADERS = ("forwarded", "x-real-ip")


def _proxy_headers(request: Request) -> list[str]:
    return sorted(
        {
            name.lower()
            for name in request.headers
            if name.lower().startswith(_PROXY_HEADER_PREFIXES) or name.lower() in _PROXY_HEADERS
        }
    )


def require_user(request: Request) -> str:
    """Return the Tailscale login of the dashboard user."""
    settings = request.app.state.settings
    login = request.headers.get(TAILSCALE_LOGIN_HEADER, "").strip()

    if not login:
        if settings.dev_user:
            proxied = _proxy_headers(request)
            if proxied:
                # Came through `tailscale serve` (or another proxy): DEV_USER was
                # left set on a machine that is reachable from the tailnet.
                log.error(
                    "DEV_USER bypass refused for a proxied request from %s (headers: %s); "
                    "unset DEVICEHUB_DEV_USER on this machine",
                    _client(request),
                    ", ".join(proxied),
                )
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED,
                    "Tailscale identity required (DEV_USER does not apply to proxied requests)",
                )
            return settings.dev_user
        log.warning("user request without Tailscale identity from %s", _client(request))
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Tailscale identity required")

    # An empty allow-list denies everyone: being on the tailnet is not enough.
    if login.lower() not in settings.allowed_user_set:
        log.warning("user %r is not in DEVICEHUB_ALLOWED_USERS", login)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "user is not allowed")
    return login


# Sent by the dashboard's own scripts on every change request; why, see
# require_dashboard_write (plan 11.2).
CSRF_HEADER = "X-DeviceHub-Request"


def require_dashboard_write(request: Request) -> None:
    """Refuse change requests that did not come from the dashboard's own scripts.

    `tailscale serve` adds the user's identity to any request the browser
    sends, including ones a different site triggers (CSRF). A browser only
    lets a page add a custom header on a cross-origin request after a CORS
    preflight, which this server never approves, so requiring the header
    shuts those out. Sec-Fetch-Site, when sent, is checked as well.
    """
    if request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"missing {CSRF_HEADER} header")
    if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cross-site request refused")
