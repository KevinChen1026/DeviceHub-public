"""Deleting devices, removing tokens, and the audit trail of both (設定 page)."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.rollup import apply_retention
from app.core.timeutil import utcnow
from app.models import (
    ACTION_WOL,
    SOURCE_WEB,
    TASK_RUNNING,
    TASK_SUCCEEDED,
    ApiToken,
    AuditLog,
    Device,
    Task,
)
from conftest import DEV_USER, bearer, heartbeat_body

DEVICES = "/api/settings/devices"
TOKENS = "/api/settings/tokens"
AUDIT = "/api/settings/audit"
WRITE = {"X-DeviceHub-Request": "1"}


def _device(client, name="DESKTOP", **overrides) -> int:
    body = {
        "name": name,
        "device_type": "desktop",
        "network_location": "home",
        "lan_ip": "192.168.0.123",
        "probe_port": 22,
    }
    body.update(overrides)
    response = client.post(DEVICES, json=body, headers=WRITE)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _issue(client, device_id: int) -> dict:
    return client.post(f"{DEVICES}/{device_id}/tokens", headers=WRITE).json()


def _heartbeat(client, token: str) -> int:
    return client.post(
        "/api/agent/heartbeat", json=heartbeat_body(), headers=bearer(token)
    ).status_code


def _audit(client) -> list[dict]:
    return client.get(AUDIT).json()["entries"]


def _task(client, device_id: int, status: str) -> None:
    now = utcnow()
    with client.app.state.session_factory.begin() as session:
        session.add(
            Task(
                device_id=device_id,
                action=ACTION_WOL,
                source=SOURCE_WEB,
                requested_by=DEV_USER,
                status=status,
                requested_at=now,
            )
        )


# ---------- deleting a device ----------


def test_deleting_a_device_removes_its_data_and_stops_its_agent(client):
    device_id = _device(client)
    other_id = _device(client, name="LAPTOP")
    issued = _issue(client, device_id)
    assert _heartbeat(client, issued["token"]) == 200
    client.app.state.store.flush(client.app.state.session_factory)
    _task(client, device_id, TASK_SUCCEEDED)

    response = client.delete(
        f"{DEVICES}/{device_id}", params={"confirm_name": "DESKTOP"}, headers=WRITE
    )
    assert response.status_code == 204

    assert [d["name"] for d in client.get(DEVICES).json()["devices"]] == ["LAPTOP"]
    with client.app.state.session_factory() as session:
        assert session.scalars(select(Task)).all() == []
        assert session.scalars(select(ApiToken)).all() == []
        assert session.get(Device, other_id) is not None
    # The in-memory state is gone too, so no ghost device is flushed back.
    assert client.app.state.store.get(device_id) is None
    assert _heartbeat(client, issued["token"]) == 401


def test_delete_needs_the_exact_name(client):
    device_id = _device(client)
    url = f"{DEVICES}/{device_id}"
    for params in ({}, {"confirm_name": "desktop"}, {"confirm_name": "OTHER"}):
        assert client.delete(url, params=params, headers=WRITE).status_code == 400
    assert len(client.get(DEVICES).json()["devices"]) == 1


def test_delete_of_a_missing_device_is_404(client):
    response = client.delete(f"{DEVICES}/999", params={"confirm_name": "X"}, headers=WRITE)
    assert response.status_code == 404


def test_delete_needs_the_dashboard_header(client):
    device_id = _device(client)
    response = client.delete(f"{DEVICES}/{device_id}", params={"confirm_name": "DESKTOP"})
    assert response.status_code == 403
    assert len(client.get(DEVICES).json()["devices"]) == 1


def test_a_device_with_a_running_task_cannot_be_deleted(client):
    device_id = _device(client)
    _task(client, device_id, TASK_RUNNING)
    response = client.delete(
        f"{DEVICES}/{device_id}", params={"confirm_name": "DESKTOP"}, headers=WRITE
    )
    assert response.status_code == 409
    assert len(client.get(DEVICES).json()["devices"]) == 1


# ---------- removing tokens ----------


def test_a_valid_token_that_was_used_must_be_revoked_before_removal(client):
    device_id = _device(client)
    issued = _issue(client, device_id)
    token_id = issued["info"]["id"]
    assert _heartbeat(client, issued["token"]) == 200

    assert client.delete(f"{TOKENS}/{token_id}", headers=WRITE).status_code == 409
    assert len(client.get(TOKENS).json()["tokens"]) == 1

    client.post(f"{TOKENS}/{token_id}/revoke", headers=WRITE)
    assert client.delete(f"{TOKENS}/{token_id}", headers=WRITE).json() == {"removed": 1}
    assert client.get(TOKENS).json()["tokens"] == []


def test_a_token_nobody_used_can_be_removed_at_once(client):
    token_id = _issue(client, _device(client))["info"]["id"]
    assert client.delete(f"{TOKENS}/{token_id}", headers=WRITE).status_code == 200
    assert client.get(TOKENS).json()["tokens"] == []


def test_remove_revoked_leaves_valid_tokens_alone(client):
    device_id = _device(client)
    keep = _issue(client, device_id)
    assert _heartbeat(client, keep["token"]) == 200
    for _ in range(2):
        gone = _issue(client, device_id)["info"]["id"]
        client.post(f"{TOKENS}/{gone}/revoke", headers=WRITE)

    assert client.post(f"{TOKENS}/remove-revoked", headers=WRITE).json() == {"removed": 2}
    assert [t["id"] for t in client.get(TOKENS).json()["tokens"]] == [keep["info"]["id"]]
    assert client.post(f"{TOKENS}/remove-revoked", headers=WRITE).json() == {"removed": 0}


def test_token_removal_needs_the_header_and_an_existing_token(client):
    token_id = _issue(client, _device(client))["info"]["id"]
    assert client.delete(f"{TOKENS}/{token_id}").status_code == 403
    assert client.post(f"{TOKENS}/remove-revoked").status_code == 403
    assert client.delete(f"{TOKENS}/999", headers=WRITE).status_code == 404


# ---------- audit trail ----------


def test_every_change_is_recorded_newest_first(client):
    device_id = _device(client)
    issued = _issue(client, device_id)
    client.post(f"{TOKENS}/{issued['info']['id']}/revoke", headers=WRITE)
    client.delete(f"{TOKENS}/{issued['info']['id']}", headers=WRITE)
    client.delete(f"{DEVICES}/{device_id}", params={"confirm_name": "DESKTOP"}, headers=WRITE)

    entries = _audit(client)
    assert [e["action"] for e in entries] == [
        "device_deleted",
        "token_removed",
        "token_revoked",
        "token_issued",
        "device_added",
    ]
    assert {e["actor"] for e in entries} == {DEV_USER}
    assert {e["subject"] for e in entries} == {"DESKTOP"}
    assert entries[0]["detail"] == "連同 0 個 Token 與所有歷史資料"
    assert entries[1]["detail"].endswith("（已撤銷）")


def test_the_trail_outlives_the_device_and_never_holds_a_token(client):
    device_id = _device(client)
    issued = _issue(client, device_id)
    client.delete(f"{DEVICES}/{device_id}", params={"confirm_name": "DESKTOP"}, headers=WRITE)

    response = client.get(AUDIT)
    assert issued["token"] not in response.text
    issued_entry = [e for e in response.json()["entries"] if e["action"] == "token_issued"][0]
    assert issued_entry["detail"] == f"{issued['token'][:10]}…"
    assert issued_entry["subject"] == "DESKTOP"
    assert client.get(DEVICES).json()["devices"] == []


def test_an_edit_records_which_fields_changed_but_not_their_values(client):
    device_id = _device(client)
    body = client.get(DEVICES).json()["devices"][0]
    body.update(name="PC", probe_port=3389, lan_ip="192.168.0.77")
    assert client.put(f"{DEVICES}/{device_id}", json=body, headers=WRITE).status_code == 200

    entry = _audit(client)[0]
    assert entry["action"] == "device_updated"
    assert entry["subject"] == "PC"
    assert entry["detail"] == "名稱、區網 IP、探測埠（原名稱 DESKTOP）"
    assert "192.168.0.77" not in entry["detail"]


def test_saving_without_changes_records_nothing(client):
    device_id = _device(client)
    body = client.get(DEVICES).json()["devices"][0]
    client.put(f"{DEVICES}/{device_id}", json=body, headers=WRITE)
    assert [e["action"] for e in _audit(client)] == ["device_added"]


def test_failed_changes_leave_no_record(client):
    _device(client)
    duplicate = client.post(
        DEVICES,
        json={
            "name": "DESKTOP",
            "device_type": "desktop",
            "network_location": "home",
            "lan_ip": "192.168.0.9",
        },
        headers=WRITE,
    )
    assert duplicate.status_code == 409
    client.delete(f"{DEVICES}/1", params={"confirm_name": "wrong"}, headers=WRITE)
    assert [e["action"] for e in _audit(client)] == ["device_added"]


def test_revoking_twice_is_recorded_once(client):
    token_id = _issue(client, _device(client))["info"]["id"]
    for _ in range(2):
        client.post(f"{TOKENS}/{token_id}/revoke", headers=WRITE)
    assert [e["action"] for e in _audit(client)].count("token_revoked") == 1


def test_audit_limit_is_validated(client):
    assert client.get(AUDIT, params={"limit": 0}).status_code == 422
    assert client.get(AUDIT, params={"limit": 501}).status_code == 422


def test_old_audit_rows_are_deleted_by_retention(client):
    state = client.app.state
    now = utcnow()
    with state.session_factory.begin() as session:
        for days in (800, 10):
            session.add(
                AuditLog(
                    occurred_at=now - timedelta(days=days),
                    actor=DEV_USER,
                    action="device_added",
                    subject=f"d{days}",
                )
            )
        assert apply_retention(session, now, state.settings) == 1
    assert [e["subject"] for e in _audit(client)] == ["d10"]


@pytest.mark.parametrize("path", [AUDIT])
def test_the_trail_needs_a_user(tmp_path, path):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from conftest import make_settings

    settings = make_settings(tmp_path, dev_user="", allowed_users="owner@example.com")
    with TestClient(create_app(settings)) as prod_client:
        assert prod_client.get(path).status_code == 401
