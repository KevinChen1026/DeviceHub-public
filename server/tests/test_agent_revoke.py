"""POST /api/agent/revoke: an agent gives up its own token (on uninstall)."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.timeutil import utcnow
from app.models import TOKEN_TYPE_SERVICE, ApiToken, AuditLog, Device
from conftest import bearer, heartbeat_body

REVOKE = "/api/agent/revoke"
HEARTBEAT = "/api/agent/heartbeat"
WHOAMI = "/api/agent/whoami"


def _token_row(client, token_id: int) -> ApiToken:
    with client.app.state.session_factory() as session:
        return session.get(ApiToken, token_id)


def _token_ids(client) -> list[int]:
    with client.app.state.session_factory() as session:
        return list(session.scalars(select(ApiToken.id).order_by(ApiToken.id)))


def _audit(client) -> list[AuditLog]:
    with client.app.state.session_factory() as session:
        return list(session.scalars(select(AuditLog).order_by(AuditLog.id)))


def test_revoke_turns_off_exactly_the_calling_token(client, admin):
    device_id = admin.add_device("LAPTOP")
    mine = admin.issue_token(device_id)
    other = admin.issue_token(device_id)
    elsewhere = admin.issue_token(admin.add_device("DESKTOP"))
    mine_id, other_id, elsewhere_id = _token_ids(client)
    # The first one changes the status and is flushed at once; the second stays in memory.
    for _ in range(2):
        assert (
            client.post(HEARTBEAT, json=heartbeat_body(), headers=bearer(mine)).status_code == 200
        )
    used = client.app.state.store.token_last_used()[mine_id]

    response = client.post(REVOKE, headers=bearer(mine))

    assert response.status_code == 204
    assert response.content == b""
    assert _token_row(client, mine_id).revoked_at is not None
    assert _token_row(client, other_id).revoked_at is None
    assert _token_row(client, elsewhere_id).revoked_at is None
    # The store forgot its pending last-used time, which went into the row.
    assert mine_id not in client.app.state.store.token_last_used()
    assert _token_row(client, mine_id).last_used_at == used
    # The same token is refused everywhere now, this endpoint included.
    assert client.post(HEARTBEAT, json=heartbeat_body(), headers=bearer(mine)).status_code == 401
    assert client.get(WHOAMI, headers=bearer(mine)).status_code == 401
    again = client.post(REVOKE, headers=bearer(mine))
    assert again.status_code == 401
    # The setup program reads this text (see core/auth.py `_unauthorized`).
    assert again.json() == {"detail": "invalid agent token"}
    # The others keep working.
    assert client.post(HEARTBEAT, json=heartbeat_body(), headers=bearer(other)).status_code == 200
    assert client.get(WHOAMI, headers=bearer(elsewhere)).status_code == 200


def test_revoke_is_recorded_with_the_agent_as_actor(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP"))
    client.post(REVOKE, headers=bearer(token))
    client.post(REVOKE, headers=bearer(token))  # 401: nothing more recorded

    (entry,) = _audit(client)
    assert (entry.actor, entry.action, entry.subject) == ("agent:LAPTOP", "token_revoked", "LAPTOP")
    assert entry.detail == f"{token[:10]}…（Agent 自行撤銷）"
    assert token not in entry.detail
    # The settings page lists it as revoked.
    listed = client.get("/api/settings/tokens").json()["tokens"][0]
    assert listed["revoked_at"] is not None


@pytest.mark.parametrize(
    "change",
    [
        {"enabled": False},
        {"device_type": "nas"},  # agentless since the token was issued
        {"is_server": True},
    ],
)
def test_a_device_that_refuses_heartbeats_can_still_revoke(client, admin, change):
    device_id = admin.add_device("LAPTOP")
    token = admin.issue_token(device_id)
    with client.app.state.session_factory.begin() as session:
        device = session.get(Device, device_id)
        for field, value in change.items():
            setattr(device, field, value)
    assert client.post(HEARTBEAT, json=heartbeat_body(), headers=bearer(token)).status_code == 403

    assert client.post(REVOKE, headers=bearer(token)).status_code == 204
    assert client.post(REVOKE, headers=bearer(token)).status_code == 401


def test_invalid_tokens_cannot_revoke_anything(client, admin):
    device_id = admin.add_device("LAPTOP")
    expired = admin.issue_token(device_id, expires_at=utcnow() - timedelta(seconds=1))
    service = admin.issue_token(None, token_type=TOKEN_TYPE_SERVICE)
    revoked = admin.issue_token(device_id, revoked_at=utcnow())
    for token in (expired, service, revoked, "dh_not-a-real-token"):
        assert client.post(REVOKE, headers=bearer(token)).status_code == 401
    assert client.post(REVOKE).status_code == 401
    assert _audit(client) == []
    with client.app.state.session_factory() as session:
        rows = session.scalars(select(ApiToken)).all()
    assert [r.revoked_at is not None for r in rows] == [False, False, True]


def test_a_user_identity_cannot_revoke_through_the_agent_route(client, admin):
    token_holder = admin.add_device("LAPTOP")
    admin.issue_token(token_holder)
    # The default client has DEV_USER; that opens dashboard routes only.
    assert client.post(REVOKE, headers={"X-DeviceHub-Request": "1"}).status_code == 401
    assert _token_row(client, _token_ids(client)[0]).revoked_at is None
