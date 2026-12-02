import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import settings as settings_api
from app.main import create_app
from app.models import ApiToken, AuditLog
from conftest import full_settings, heartbeat_body, make_settings

URL = "/api/settings/devices"
WRITE = {"X-DeviceHub-Request": "1"}


def _home(**overrides) -> dict:
    body = {
        "name": "DESKTOP",
        "device_type": "desktop",
        "network_location": "home",
        "lan_ip": "192.168.0.123",
        "tailscale_address": "",
        "mac_address": "aa-bb-cc-dd-ee-ff",
        "probe_port": 22,
        "rdp_port": 3389,
        "wol_enabled": True,
        "enabled": True,
    }
    body.update(overrides)
    return body


def _remote(**overrides) -> dict:
    body = {
        "name": "LAPTOP",
        "device_type": "laptop",
        "network_location": "remote",
        "tailscale_address": "laptop.tail1234.ts.net",
        "probe_port": 22,
    }
    body.update(overrides)
    return body


def test_add_home_device_probes_the_lan_ip(client):
    response = client.post(URL, json=_home(tailscale_address="100.80.1.2"), headers=WRITE)
    assert response.status_code == 201
    body = response.json()
    assert body["probe_target"] == "192.168.0.123:22"
    assert body["mac_address"] == "AA:BB:CC:DD:EE:FF"
    assert body["tailscale_address"] == "100.80.1.2"
    # The new device shows up for the monitor and the dashboard.
    names = [d["name"] for d in client.get("/api/devices").json()["devices"]]
    assert names == ["DESKTOP"]


def test_addresses_are_kept_where_the_user_put_them(client):
    # Nothing is reclassified by its look: a 100.x LAN IP stays a LAN IP.
    body = client.post(URL, json=_home(lan_ip="100.70.0.5"), headers=WRITE).json()
    assert (body["lan_ip"], body["probe_target"]) == ("100.70.0.5", "100.70.0.5:22")


def test_broadcast_address_is_kept_for_home_devices_only(client):
    body = client.post(URL, json=_home(wol_broadcast=" 192.168.0.255 "), headers=WRITE).json()
    assert body["wol_broadcast"] == "192.168.0.255"

    cleared = client.put(
        f"{URL}/{body['id']}", json=full_settings(_home(wol_broadcast="")), headers=WRITE
    )
    assert cleared.json()["wol_broadcast"] is None

    bad = client.post(URL, json=_home(name="B", wol_broadcast="lan"), headers=WRITE)
    assert bad.status_code == 422
    assert "廣播位址格式不正確" in bad.text

    remote = client.post(URL, json=_remote(wol_broadcast="192.168.0.255"), headers=WRITE).json()
    assert remote["wol_broadcast"] is None


def test_remote_device_probes_tailscale_and_drops_lan_settings(client):
    data = _remote(lan_ip="192.168.0.50", mac_address="AA:BB:CC:DD:EE:FF", wol_enabled=True)
    body = client.post(URL, json=data, headers=WRITE).json()
    assert body["probe_target"] == "laptop.tail1234.ts.net:22"
    assert (body["lan_ip"], body["mac_address"], body["wol_enabled"]) == (None, None, False)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_home(lan_ip=""), "家中設備需要填寫區網 IP"),
        (_remote(tailscale_address=""), "外地設備需要填寫 Tailscale 位址"),
        (_home(lan_ip="192.168.0.300"), "區網 IP 格式不正確"),
        (_home(mac_address="", wol_enabled=True), "需要填寫 MAC 位址"),
        (_home(mac_address="AA:BB"), "MAC 位址格式不正確"),
        (_remote(tailscale_address="bad host!"), "Tailscale 位址需為 IP 或主機名稱"),
    ],
)
def test_invalid_settings_are_explained(client, data, message):
    response = client.post(URL, json=data, headers=WRITE)
    assert response.status_code == 422
    assert message in str(response.json()["detail"])


def test_location_is_required(client):
    data = _home()
    del data["network_location"]
    assert client.post(URL, json=data, headers=WRITE).status_code == 422


def test_duplicate_name_is_a_conflict(client):
    client.post(URL, json=_home(), headers=WRITE)
    response = client.post(URL, json=_home(), headers=WRITE)
    assert response.status_code == 409


def test_edit_moves_the_probe_with_the_location(client):
    device_id = client.post(
        URL, json=_home(tailscale_address="pc.tail1234.ts.net"), headers=WRITE
    ).json()["id"]
    data = _home(network_location="remote", tailscale_address="pc.tail1234.ts.net")
    response = client.put(f"{URL}/{device_id}", json=full_settings(data), headers=WRITE)
    assert response.status_code == 200
    assert response.json()["probe_target"] == "pc.tail1234.ts.net:22"
    detail = client.get(f"/api/devices/{device_id}").json()
    assert (detail["network_location"], detail["probe_target"]) == (
        "remote",
        "pc.tail1234.ts.net:22",
    )


def test_disabled_devices_stay_in_the_settings_list(client):
    device_id = client.post(URL, json=_home(), headers=WRITE).json()["id"]
    client.put(f"{URL}/{device_id}", json=full_settings(_home(enabled=False)), headers=WRITE)
    assert [d["enabled"] for d in client.get(URL).json()["devices"]] == [False]
    assert client.get("/api/devices").json()["devices"] == []


def test_edit_of_a_missing_device_is_404(client):
    assert client.put(f"{URL}/999", json=full_settings(_home()), headers=WRITE).status_code == 404


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-DeviceHub-Request": "0"},
        {"X-DeviceHub-Request": "1", "Sec-Fetch-Site": "cross-site"},
    ],
)
def test_writes_without_the_dashboard_header_are_refused(client, headers):
    assert client.post(URL, json=_home(), headers=headers).status_code == 403
    assert client.get(URL).json()["devices"] == []


def test_settings_need_a_user(tmp_path):
    settings = make_settings(tmp_path, dev_user="", allowed_users="owner@example.com")
    with TestClient(create_app(settings)) as prod_client:
        assert prod_client.get(URL).status_code == 401
        assert prod_client.post(URL, json=_home(), headers=WRITE).status_code == 401


# ---------- agent tokens ----------

TOKENS = "/api/settings/tokens"


def _device(client, **overrides) -> int:
    return client.post(URL, json=_home(**overrides), headers=WRITE).json()["id"]


def _heartbeat(client, token: str) -> int:
    response = client.post(
        "/api/agent/heartbeat", json=heartbeat_body(), headers={"Authorization": f"Bearer {token}"}
    )
    return response.status_code


def test_issued_token_is_shown_once_and_works(client):
    device_id = _device(client)
    response = client.post(f"{URL}/{device_id}/tokens", headers=WRITE)
    assert response.status_code == 201
    body = response.json()
    token = body["token"]
    assert token.startswith("dh_")
    assert body["info"]["device_name"] == "DESKTOP"
    assert _heartbeat(client, token) == 200

    listed = client.get(TOKENS).json()["tokens"]
    assert [t["token_prefix"] for t in listed] == [token[:10]]
    # The list never carries the token itself.
    assert token not in client.get(TOKENS).text
    # The use shows up before the next flush to the database.
    assert listed[0]["last_used_at"] is not None


def test_revoked_token_stops_working_at_once(client):
    device_id = _device(client)
    issued = client.post(f"{URL}/{device_id}/tokens", headers=WRITE).json()
    token_id = issued["info"]["id"]
    response = client.post(f"{TOKENS}/{token_id}/revoke", headers=WRITE)
    assert response.status_code == 200
    first = response.json()["revoked_at"]
    assert first is not None
    assert _heartbeat(client, issued["token"]) == 401
    # Revoking again keeps the first time.
    again = client.post(f"{TOKENS}/{token_id}/revoke", headers=WRITE).json()
    assert again["revoked_at"] == first


def test_revoking_writes_the_last_use_held_in_memory(client):
    # P3-37: a use since the last flush is in the answer and in the database,
    # and the store holds nothing more for the token.
    device_id = _device(client)
    issued = client.post(f"{URL}/{device_id}/tokens", headers=WRITE).json()
    token_id = issued["info"]["id"]
    # The first one changes the status and is flushed at once; the second stays in memory.
    assert _heartbeat(client, issued["token"]) == 200
    assert _heartbeat(client, issued["token"]) == 200
    store = client.app.state.store
    used = store.token_last_used()[token_id]

    revoked = client.post(f"{TOKENS}/{token_id}/revoke", headers=WRITE).json()

    assert revoked["last_used_at"] is not None
    assert token_id not in store.token_last_used()
    with client.app.state.session_factory() as session:
        assert session.get(ApiToken, token_id).last_used_at == used
    (listed,) = client.get(TOKENS).json()["tokens"]
    assert listed["last_used_at"] == revoked["last_used_at"]


def test_two_revokes_at_once_are_audited_once(client, monkeypatch):
    # P3-37: the second request reads the token before the first has revoked it.
    device_id = _device(client)
    token_id = client.post(f"{URL}/{device_id}/tokens", headers=WRITE).json()["info"]["id"]
    real = settings_api._device_names
    answers = []
    started = []

    def other_request_first(session):
        if not started:
            started.append(True)
            answers.append(client.post(f"{TOKENS}/{token_id}/revoke", headers=WRITE))
        return real(session)

    monkeypatch.setattr(settings_api, "_device_names", other_request_first)
    first = client.post(f"{TOKENS}/{token_id}/revoke", headers=WRITE)

    (other,) = answers
    assert (first.status_code, other.status_code) == (200, 200)
    assert first.json()["revoked_at"] == other.json()["revoked_at"]
    with client.app.state.session_factory() as session:
        entries = session.scalars(select(AuditLog).where(AuditLog.action == "token_revoked")).all()
    assert len(entries) == 1


def test_a_new_token_leaves_the_old_one_working(client):
    device_id = _device(client)
    old = client.post(f"{URL}/{device_id}/tokens", headers=WRITE).json()["token"]
    new = client.post(f"{URL}/{device_id}/tokens", headers=WRITE).json()["token"]
    assert (_heartbeat(client, old), _heartbeat(client, new)) == (200, 200)


def test_no_agent_tokens_for_agentless_devices(client):
    device_id = _device(client, name="NAS", device_type="nas", mac_address="", wol_enabled=False)
    assert client.post(f"{URL}/{device_id}/tokens", headers=WRITE).status_code == 400


@pytest.mark.parametrize("path", [f"{URL}/1/tokens", f"{TOKENS}/1/revoke"])
def test_token_writes_need_the_dashboard_header(client, path):
    _device(client)
    client.post(f"{URL}/1/tokens", headers=WRITE)
    assert client.post(path).status_code == 403


def test_tokens_of_missing_things_are_404(client):
    assert client.post(f"{URL}/999/tokens", headers=WRITE).status_code == 404
    assert client.post(f"{TOKENS}/999/revoke", headers=WRITE).status_code == 404


@pytest.mark.parametrize("address", ["0.0.0.0", "::", "224.0.0.1", "ff02::1", "255.255.255.255"])
def test_lan_ip_rejects_addresses_that_cannot_be_a_device(client, address):
    response = client.post(URL, json=_home(lan_ip=address), headers=WRITE)
    assert response.status_code == 422
    assert "區網 IP" in response.text


def test_lan_ip_keeps_ordinary_and_loopback_addresses_and_broadcast_stays_allowed(client):
    assert client.post(URL, json=_home(lan_ip="127.0.0.1"), headers=WRITE).status_code == 201
    body = _home(name="OTHER", lan_ip="192.168.0.20", wol_broadcast="255.255.255.255")
    assert client.post(URL, json=body, headers=WRITE).status_code == 201


def test_put_without_every_field_is_refused_and_changes_nothing(client):
    # PUT replaces the record: a left-out field is an error, never a silent reset.
    device_id = client.post(URL, json=_home(), headers=WRITE).json()["id"]
    body = full_settings(_home(name="RENAMED"))
    del body["rdp_port"]
    del body["is_server"]
    response = client.put(f"{URL}/{device_id}", json=body, headers=WRITE)
    assert response.status_code == 422
    missing = sorted(e["loc"][-1] for e in response.json()["detail"] if e["type"] == "missing")
    assert missing == ["is_server", "rdp_port"]
    device = client.get(URL).json()["devices"][0]
    assert (device["name"], device["rdp_port"], device["probe_port"]) == ("DESKTOP", 3389, 22)


def test_put_with_explicit_nulls_clears_the_fields(client):
    device_id = client.post(URL, json=_home(), headers=WRITE).json()["id"]
    body = full_settings(_home(rdp_port=None, probe_port=""))
    updated = client.put(f"{URL}/{device_id}", json=body, headers=WRITE).json()
    assert (updated["rdp_port"], updated["probe_port"]) == (None, None)


def test_post_may_still_leave_optional_fields_out(client):
    response = client.post(URL, json=_remote(), headers=WRITE)
    assert response.status_code == 201
    assert (response.json()["rdp_port"], response.json()["enabled"]) == (None, True)


def test_the_put_model_matches_the_post_model_except_for_defaults():
    from app.schemas.settings import DeviceSettingsIn, DeviceSettingsReplace

    assert DeviceSettingsReplace.model_fields.keys() == DeviceSettingsIn.model_fields.keys()
    for name, put in DeviceSettingsReplace.model_fields.items():
        post = DeviceSettingsIn.model_fields[name]
        assert put.is_required(), name
        assert (put.annotation, put.metadata) == (post.annotation, post.metadata), name


def test_put_runs_the_same_validators(client):
    device_id = client.post(URL, json=_home(), headers=WRITE).json()["id"]
    for bad in ({"probe_port": 70000}, {"lan_ip": "nope"}, {"name": "A​B"}):
        response = client.put(f"{URL}/{device_id}", json=full_settings(_home(**bad)), headers=WRITE)
        assert response.status_code == 422, bad
    # Blank strings still mean "none", and the MAC is still normalised.
    body = full_settings(_home(wol_broadcast="  ", mac_address="aa-bb-cc-dd-ee-01"))
    updated = client.put(f"{URL}/{device_id}", json=body, headers=WRITE).json()
    assert (updated["wol_broadcast"], updated["mac_address"]) == (None, "AA:BB:CC:DD:EE:01")
