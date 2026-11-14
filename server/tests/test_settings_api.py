import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from conftest import make_settings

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
    response = client.put(f"{URL}/{device_id}", json=data, headers=WRITE)
    assert response.status_code == 200
    assert response.json()["probe_target"] == "pc.tail1234.ts.net:22"
    detail = client.get(f"/api/devices/{device_id}").json()
    assert (detail["network_location"], detail["probe_target"]) == (
        "remote",
        "pc.tail1234.ts.net:22",
    )


def test_disabled_devices_stay_in_the_settings_list(client):
    device_id = client.post(URL, json=_home(), headers=WRITE).json()["id"]
    client.put(f"{URL}/{device_id}", json=_home(enabled=False), headers=WRITE)
    assert [d["enabled"] for d in client.get(URL).json()["devices"]] == [False]
    assert client.get("/api/devices").json()["devices"] == []


def test_edit_of_a_missing_device_is_404(client):
    assert client.put(f"{URL}/999", json=_home(), headers=WRITE).status_code == 404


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
