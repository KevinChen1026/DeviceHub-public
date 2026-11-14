from fastapi.testclient import TestClient
from test_status import Checks

from app.main import create_app
from conftest import Admin, bearer, heartbeat_body, make_settings
from devicehub_shared import PROTOCOL_VERSION

URL = "/api/agent/heartbeat"
GiB = 1024**3


def _metrics(**extra) -> dict:
    return {
        "cpu_percent": 30,
        "ram_used_bytes": 8 * GiB,
        "ram_total_bytes": 16 * GiB,
        **extra,
    }


def _disk(mount: str, used_gib: int, total_gib: int = 100) -> dict:
    return {"mount": mount, "used_bytes": used_gib * GiB, "total_bytes": total_gib * GiB}


def _listed(client, name: str) -> dict:
    return next(d for d in client.get("/api/devices").json()["devices"] if d["name"] == name)


def test_detail_shows_probe_and_connection_info(client, admin):
    device_id = admin.add_device(
        "DESKTOP",
        "desktop",
        tailscale_address="desktop.example.ts.net",
        lan_ip="192.168.1.20",
        mac_address="AA:BB:CC:DD:EE:FF",
        probe_port=22,
        rdp_port=3389,
        wol_enabled=True,
        power_control="ssh",
    )
    token = admin.issue_token(device_id)
    client.post(URL, json=heartbeat_body(), headers=bearer(token))
    checks = Checks(client)
    checks.reachable = False
    checks.run()

    body = client.get(f"/api/devices/{device_id}").json()
    assert body["name"] == "DESKTOP"
    # A home device is probed on its LAN IP even when it also has a Tailscale address.
    assert body["probe_target"] == "192.168.1.20:22"
    assert body["rdp_address"] == "desktop.example.ts.net:3389"
    assert body["lan_ip"] == "192.168.1.20"
    assert body["mac_address"] == "AA:BB:CC:DD:EE:FF"
    assert (body["wol_enabled"], body["power_control"]) == (True, "ssh")
    # One failed probe is counted but does not mark the network down yet.
    assert (body["consecutive_failures"], body["offline_after_failures"]) == (1, 3)
    assert body["last_probe_at"] is not None
    assert body["last_success_at"] is not None
    assert (body["protocol_version"], body["server_protocol_version"]) == (
        PROTOCOL_VERSION,
        PROTOCOL_VERSION,
    )


def test_detail_of_a_device_without_targets(client, admin):
    device_id = admin.add_device("LAPTOP", "laptop")
    body = client.get(f"/api/devices/{device_id}").json()
    assert body["probe_target"] is None
    assert body["rdp_address"] is None
    assert body["status"] == "unknown"
    assert body["system_disk"] is None
    assert body["last_probe_at"] is None


def test_detail_of_a_missing_device_is_404(client):
    assert client.get("/api/devices/999").status_code == 404


def test_list_carries_network_rate_and_system_disk(client, admin):
    device_id = admin.add_device("DESKTOP", "desktop")
    token = admin.issue_token(device_id)
    disks = [_disk("D:\\", 10), _disk("C:\\", 72)]
    metrics = _metrics(net_rx_bps=1000.0, net_tx_bps=250.0, disks=disks)
    client.post(URL, json=heartbeat_body(metrics=metrics), headers=bearer(token))

    desktop = _listed(client, "DESKTOP")
    assert (desktop["net_rx_bps"], desktop["net_tx_bps"]) == (1000.0, 250.0)
    assert desktop["system_disk"]["mount"] == "C:\\"
    assert desktop["system_disk"]["used_bytes"] == 72 * GiB


def test_root_mount_is_the_system_disk_on_linux(client, admin):
    device_id = admin.add_device("PI", "raspberry_pi")
    token = admin.issue_token(device_id)
    metrics = _metrics(disks=[_disk("/boot/firmware", 1), _disk("/", 40)])
    client.post(URL, json=heartbeat_body(metrics=metrics), headers=bearer(token))
    assert _listed(client, "PI")["system_disk"]["mount"] == "/"


def test_system_disk_is_read_back_after_a_restart(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        admin = Admin(first)
        device_id = admin.add_device("DESKTOP", "desktop")
        token = admin.issue_token(device_id)
        metrics = _metrics(disks=[_disk("C:\\", 50)])
        first.post(URL, json=heartbeat_body(metrics=metrics), headers=bearer(token))
        first.app.state.store.flush(first.app.state.session_factory)

    with TestClient(create_app(settings)) as second:
        assert _listed(second, "DESKTOP")["system_disk"]["mount"] == "C:\\"
