from datetime import timedelta

import pytest

from app.core.timeutil import utcnow
from app.models import TOKEN_TYPE_SERVICE
from conftest import bearer, heartbeat_body

URL = "/api/agent/heartbeat"


def devices_by_name(client) -> dict:
    return {d["name"]: d for d in client.get("/api/devices").json()["devices"]}


def test_health_needs_no_authentication(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_valid_heartbeat_shows_up_in_the_device_list(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP"))

    response = client.post(URL, json=heartbeat_body(), headers=bearer(token))

    assert response.status_code == 200
    assert response.json()["tasks"] == []
    device = devices_by_name(client)["LAPTOP"]
    assert device["agent_status"] == "ok"
    assert device["cpu_percent"] == 12.5
    assert device["ram_total_bytes"] == 16 * 1024**3
    assert device["hostname"] == "TEST-HOST"
    assert device["seconds_since_seen"] < 5


def test_device_without_heartbeat_is_unknown(client, admin):
    admin.add_device("SILENT")

    device = devices_by_name(client)["SILENT"]

    assert device["agent_status"] == "unknown"
    assert device["last_seen_at"] is None


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer dh_not-a-real-token"},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer "},
    ],
)
def test_missing_or_unknown_token_is_rejected(client, admin, headers):
    admin.add_device("LAPTOP")

    response = client.post(URL, json=heartbeat_body(), headers=headers)

    assert response.status_code == 401
    assert devices_by_name(client)["LAPTOP"]["agent_status"] == "unknown"


def test_revoked_token_is_rejected(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP"), revoked_at=utcnow())

    assert client.post(URL, json=heartbeat_body(), headers=bearer(token)).status_code == 401


def test_expired_token_is_rejected(client, admin):
    token = admin.issue_token(
        admin.add_device("LAPTOP"), expires_at=utcnow() - timedelta(seconds=1)
    )

    assert client.post(URL, json=heartbeat_body(), headers=bearer(token)).status_code == 401


def test_service_token_cannot_send_heartbeats(client, admin):
    token = admin.issue_token(None, token_type=TOKEN_TYPE_SERVICE)

    assert client.post(URL, json=heartbeat_body(), headers=bearer(token)).status_code == 401


def test_disabled_device_is_rejected(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP", enabled=False))

    assert client.post(URL, json=heartbeat_body(), headers=bearer(token)).status_code == 403


def test_agent_cannot_report_for_another_device(client, admin):
    token_a = admin.issue_token(admin.add_device("DEVICE-A"))
    admin.add_device("DEVICE-B")

    # Claims to be DEVICE-B in every field an agent controls.
    body = heartbeat_body(hostname="DEVICE-B", device_id=2, name="DEVICE-B")
    assert client.post(URL, json=body, headers=bearer(token_a)).status_code == 200

    devices = devices_by_name(client)
    assert devices["DEVICE-A"]["agent_status"] == "ok"
    assert devices["DEVICE-B"]["agent_status"] == "unknown"
    assert devices["DEVICE-B"]["last_seen_at"] is None


def test_unsupported_protocol_version_is_rejected(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP"))

    response = client.post(URL, json=heartbeat_body(protocol_version=999), headers=bearer(token))

    assert response.status_code == 400
    assert devices_by_name(client)["LAPTOP"]["agent_status"] == "unknown"


def test_out_of_range_metrics_are_rejected(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP"))
    body = heartbeat_body(metrics={"cpu_percent": 250, "ram_used_bytes": 1, "ram_total_bytes": 2})

    assert client.post(URL, json=body, headers=bearer(token)).status_code == 422


def test_whoami_names_the_device_without_recording_a_heartbeat(client, admin):
    device_id = admin.add_device("LAPTOP", "laptop")
    token = admin.issue_token(device_id)
    body = client.get("/api/agent/whoami", headers=bearer(token)).json()
    assert (body["device_id"], body["device_name"]) == (device_id, "LAPTOP")
    assert devices_by_name(client)["LAPTOP"]["last_seen_at"] is None
    assert body["last_seen_at"] is None

    client.post(URL, json=heartbeat_body(), headers=bearer(token))
    after = client.get("/api/agent/whoami", headers=bearer(token)).json()
    assert after["last_seen_at"] is not None
    assert 0 <= after["seconds_since_seen"] < 5


def test_whoami_rejects_a_bad_token(client):
    assert client.get("/api/agent/whoami", headers=bearer("dh_nope")).status_code == 401


def test_whoami_for_a_device_deleted_after_the_token_check_is_401(client):
    # The device (and its token) went away between require_agent and the lookup.
    from app.core.auth import AgentIdentity, require_agent

    client.app.dependency_overrides[require_agent] = lambda: AgentIdentity(
        token_id=1, device_id=999
    )
    try:
        response = client.get("/api/agent/whoami", headers=bearer("dh_whatever"))
    finally:
        client.app.dependency_overrides.clear()
    assert response.status_code == 401
