"""Inputs that used to turn into a 500, or into something other than what was
typed: huge ids, lone surrogates, deeply nested JSON, address look-alikes and
names that differ only in characters nobody can see (review 2026-12: P3-6,
P3-31 to P3-34)."""

import ipaddress
import json

import pytest
from pydantic import ValidationError

from app.core.names import clashing_name
from app.models import SSH_USER
from app.schemas.settings import DeviceSettingsIn, name_key, name_problem
from conftest import bearer, heartbeat_body

URL = "/api/settings/devices"
WRITE = {"X-DeviceHub-Request": "1"}
JSON = {**WRITE, "Content-Type": "application/json"}


def _home(**overrides) -> dict:
    body = {
        "name": "DESKTOP",
        "device_type": "desktop",
        "network_location": "home",
        "lan_ip": "192.168.0.123",
        "probe_port": 22,
    }
    body.update(overrides)
    return body


def _remote(**overrides) -> dict:
    body = {
        "name": "LAPTOP",
        "device_type": "laptop",
        "network_location": "remote",
        "tailscale_address": "laptop.tail1234.ts.net",
    }
    body.update(overrides)
    return body


def _post(client, path, body, headers=None):
    """POST `body` as JSON text. json.dumps writes a lone surrogate as an escape,
    which is how it reaches the server; httpx's own encoder would refuse it."""
    return client.post(path, content=json.dumps(body), headers={**JSON, **(headers or {})})


def _rejected(**fields) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        DeviceSettingsIn(**fields)
    return caught.value


def _fields_in_error(error: ValidationError) -> set[str]:
    return {str(item["loc"][-1]) for item in error.errors() if item["loc"]}


# ---------- P3-6: addresses ----------

BAD_ZONES = [
    "fe80::1%",  # empty zone
    "fe80::1%a@other.host",  # would move the ssh target
    "fe80::1%eth0\nINFO forged log line",
    "fe80::1%\x00",
    "fe80::1%eth 0",
    "fe80::1%a/b",
    "fe80::1%\ud800",
    "fe80::1%0123456789abcdef",  # longer than an interface name (15)
    "fe80::1%é",
]


@pytest.mark.parametrize("zone", BAD_ZONES)
def test_lan_ip_refuses_an_unsafe_zone_id(zone):
    assert "lan_ip" in _fields_in_error(_rejected(**_home(lan_ip=zone)))


@pytest.mark.parametrize("zone", BAD_ZONES)
def test_tailscale_address_refuses_an_unsafe_zone_id(zone):
    assert "tailscale_address" in _fields_in_error(_rejected(**_remote(tailscale_address=zone)))


@pytest.mark.parametrize("zone", ["eth0", "12", "wlan0.1", "br-lan", "en_0"])
def test_a_plain_zone_id_is_still_accepted(zone):
    device = DeviceSettingsIn(**_home(lan_ip=f"fe80::1%{zone}"))
    assert device.lan_ip == f"fe80::1%{zone}"


def test_a_zone_id_that_reaches_the_api_is_a_422_not_a_500(client):
    for zone in ("\x00", "a@other.host", "x\ny", "\ud800"):
        response = _post(client, URL, _home(lan_ip=f"fe80::1%{zone}"))
        assert response.status_code == 422, zone


def test_lan_ip_has_a_length_cap():
    # A long run of zeros is a valid IPv6 spelling once the zone is long; the
    # cap is on what is typed, before anything is parsed.
    assert "lan_ip" in _fields_in_error(_rejected(**_home(lan_ip="0" * 5000)))
    assert "lan_ip" in _fields_in_error(_rejected(**_home(lan_ip="1" * 65)))


@pytest.mark.parametrize(
    "value", ["::ffff:255.255.255.255", "::ffff:0.0.0.0", "::ffff:224.0.0.1", "::ffff:ffff:ffff"]
)
def test_lan_ip_refuses_the_broadcast_and_friends_in_ipv4_mapped_form(value):
    assert "lan_ip" in _fields_in_error(_rejected(**_home(lan_ip=value)))


def test_lan_ip_keeps_an_ordinary_mapped_address():
    stored = DeviceSettingsIn(**_home(lan_ip="::ffff:192.168.0.5")).lan_ip
    assert ipaddress.ip_address(stored) == ipaddress.ip_address("::ffff:192.168.0.5")


@pytest.mark.parametrize("value", ["0.0.0.0", "224.0.0.1", "239.255.255.250", "::"])
def test_wol_broadcast_refuses_unspecified_and_multicast(value):
    assert "wol_broadcast" in _fields_in_error(_rejected(**_home(wol_broadcast=value)))


@pytest.mark.parametrize("value", ["192.168.0.255", "255.255.255.255", "10.255.255.255"])
def test_wol_broadcast_keeps_real_broadcast_addresses(value):
    assert DeviceSettingsIn(**_home(wol_broadcast=value)).wol_broadcast == value


def test_trailing_newline_does_not_pass_the_anchored_patterns():
    # `$` matches before a final newline; the checks anchor with \Z instead.
    assert not SSH_USER.match("kevin\n")
    assert SSH_USER.match("kevin")
    assert "tailscale_address" in _fields_in_error(
        _rejected(**_remote(tailscale_address="laptop.ts\n.net"))
    )
    assert "mac_address" in _fields_in_error(
        _rejected(**_home(mac_address="AA:BB:CC:DD:EE:FF\n.", wol_enabled=True))
    )


def test_patterns_do_not_treat_look_alike_letters_as_ascii():
    # With re.IGNORECASE alone, [a-z] also matches U+017F (long s) and U+212A (Kelvin sign).
    assert "tailscale_address" in _fields_in_error(
        _rejected(**_remote(tailscale_address="ſome.ts.net"))
    )
    assert "tailscale_address" in _fields_in_error(
        _rejected(**_remote(tailscale_address="Kelvin.ts.net"))
    )


def test_ssh_user_pattern_is_anchored_at_both_ends():
    for bad in ("kevin\n", "-kevin", "kev in", "kevin\x00", "a" * 65, ""):
        assert not SSH_USER.fullmatch(bad), repr(bad)


def test_valid_addresses_are_unchanged():
    device = DeviceSettingsIn(
        **_home(
            lan_ip=" 192.168.0.123 ",
            mac_address="aa-bb-cc-dd-ee-ff",
            wol_broadcast="192.168.0.255",
            tailscale_address="Laptop.Tail1234.TS.net.",
        )
    )
    assert device.lan_ip == "192.168.0.123"
    assert device.mac_address == "AA:BB:CC:DD:EE:FF"
    assert device.tailscale_address == "laptop.tail1234.ts.net"
    assert ipaddress.ip_address(device.lan_ip)


# ---------- P3-31: ids beyond what SQLite holds ----------

HUGE = [2**63, 2**63 + 5, 10**30, -(2**63) - 1]


@pytest.mark.parametrize("device_id", HUGE)
def test_device_routes_answer_a_huge_id_with_a_4xx(client, device_id):
    for path in (
        f"/api/devices/{device_id}",
        f"/api/devices/{device_id}/status-history",
        f"/api/devices/{device_id}/metrics",
        f"/api/devices/{device_id}/disks",
        f"/devices/{device_id}",
        f"/api/tasks/{device_id}",
    ):
        assert 400 <= client.get(path).status_code < 500, path


@pytest.mark.parametrize("device_id", HUGE)
def test_changing_routes_answer_a_huge_id_with_a_4xx(client, device_id):
    body = _home()
    paths = [
        ("put", f"{URL}/{device_id}", {"json": body}),
        ("delete", f"{URL}/{device_id}?confirm_name=x", {}),
        ("post", f"{URL}/{device_id}/tokens", {}),
        ("post", f"/api/settings/tokens/{device_id}/revoke", {}),
        ("delete", f"/api/settings/tokens/{device_id}", {}),
        ("post", f"/api/devices/{device_id}/wake", {}),
        ("post", f"/api/devices/{device_id}/sleep", {}),
        ("post", f"/api/devices/{device_id}/shutdown", {}),
        ("post", f"/api/devices/{device_id}/shutdown/abort", {}),
        ("post", f"/api/devices/{device_id}/shutdown/force", {}),
        ("post", f"/api/devices/{device_id}/power/check", {}),
    ]
    for method, path, kwargs in paths:
        response = getattr(client, method)(path, headers=WRITE, **kwargs)
        assert response.status_code != 500, (method, path)
        assert 400 <= response.status_code < 500, (method, path)


@pytest.mark.parametrize("device_id", HUGE)
def test_id_query_parameters_answer_a_huge_value_with_a_4xx(client, device_id):
    assert 400 <= client.get(f"/api/tasks?device_id={device_id}").status_code < 500
    assert 400 <= client.get(f"/api/settings/audit?before={device_id}").status_code < 500


def test_the_largest_id_is_an_ordinary_404(client):
    assert client.get(f"/api/devices/{2**63 - 1}").status_code == 404


# ---------- P3-32: lone surrogates in a 422 ----------


def test_a_lone_surrogate_in_a_rejected_body_is_still_a_422(client):
    for body in (
        '{"name": "\\ud800"}',
        '{"name": "a", "device_type": "\\udfff"}',
        '{"\\ud800": 1}',
    ):
        response = client.post(URL, content=body, headers=JSON)
        assert response.status_code == 422, body
        assert response.json()["detail"], body


def test_a_lone_surrogate_in_a_heartbeat_is_a_4xx(client, admin):
    device_id = admin.add_device("PC", device_type="desktop")
    token = admin.issue_token(device_id)
    body = heartbeat_body(hostname="x" * 300 + "\ud800")
    response = _post(client, "/api/agent/heartbeat", body, bearer(token))
    assert response.status_code == 422


def test_a_surrogate_is_echoed_as_text(client):
    response = client.post(URL, content='{"name": "\\ud800"}', headers=JSON)
    assert "\\ud800" in response.text


def test_a_lone_surrogate_never_reaches_the_database(client):
    # Not in the name (a surrogate is a refused character) ...
    assert name_problem("a\ud800") is not None
    response = _post(client, URL, _home(name="a\ud800"))
    assert response.status_code == 422
    assert client.get(URL).json() == {"devices": []}


# ---------- P3-33: deeply nested JSON ----------


def _nested_object(depth: int) -> str:
    return '{"a":' * depth + "1" + "}" * depth


def _nested_array(depth: int) -> str:
    return "[" * depth + "]" * depth


@pytest.mark.parametrize("depth", [1000, 5000, 10000])
@pytest.mark.parametrize("shape", [_nested_object, _nested_array])
def test_deeply_nested_json_is_a_4xx_not_a_500(client, shape, depth):
    body = shape(depth)
    assert len(body) <= 64 * 1024
    response = client.post(URL, content=body, headers=JSON)
    assert 400 <= response.status_code < 500


def test_deeply_nested_json_in_a_known_field_is_a_4xx(client):
    head = '{"name": "x", "device_type": "desktop", "network_location": "home", "lan_ip": '
    body = head + _nested_array(3000) + "}"
    response = client.post(URL, content=body, headers=JSON)
    assert 400 <= response.status_code < 500


def test_deeply_nested_json_to_the_agent_api_is_a_4xx(client, admin):
    device_id = admin.add_device("PC", device_type="desktop")
    token = admin.issue_token(device_id)
    headers = {**bearer(token), "Content-Type": "application/json"}
    for body in (_nested_object(3000), _nested_array(3000)):
        response = client.post("/api/agent/heartbeat", content=body, headers=headers)
        assert 400 <= response.status_code < 500


def test_the_echo_of_a_normal_error_is_unchanged(client):
    response = client.post(URL, json={"name": "x", "extra": {"a": [1, 2, {"b": 3}]}}, headers=WRITE)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert {tuple(item["loc"]) for item in detail} >= {("body", "device_type")}
    assert all(item["type"] and item["msg"] for item in detail)


# ---------- P3-34: names that differ only in invisible marks ----------

CGJ = "͏"  # COMBINING GRAPHEME JOINER, a Mn that renders as nothing
VS16 = "️"  # emoji presentation selector
VS1 = "︀"
MONGOLIAN_FVS = "᠋"
TAG_A = "\U000e0061"


@pytest.mark.parametrize("hidden", [CGJ, VS16, VS1, MONGOLIAN_FVS, TAG_A, "\U000e0100"])
def test_a_name_with_an_invisible_mark_has_the_key_of_the_plain_name(hidden):
    assert name_key(f"a{hidden}b") == name_key("ab")


def test_names_that_only_differ_by_invisible_marks_clash(client):
    assert client.post(URL, json=_home(name="ab"), headers=WRITE).status_code == 201
    for hidden in (CGJ, VS16):
        response = client.post(URL, json=_remote(name=f"a{hidden}b"), headers=WRITE)
        assert response.status_code == 409, repr(hidden)


def test_clashing_name_sees_the_stored_name_without_its_marks(client, admin):
    admin.add_device(f"x{CGJ}y")
    with client.app.state.session_factory() as session:
        assert clashing_name(session, "xy") == f"x{CGJ}y"


def test_renaming_into_a_look_alike_is_refused(client):
    client.post(URL, json=_home(name="ab"), headers=WRITE)
    other = client.post(URL, json=_remote(name="cd"), headers=WRITE).json()["id"]
    body = {**_remote(name=f"a{CGJ}b"), "tailscale_address": "laptop.tail1234.ts.net"}
    from conftest import full_settings

    response = client.put(f"{URL}/{other}", json=full_settings(body), headers=WRITE)
    assert response.status_code == 409


def test_a_name_may_not_start_with_a_combining_mark():
    for mark in ("́", CGJ, "⃝", "ः"):
        assert name_problem(f"{mark}abc") is not None, repr(mark)
    assert "name" in _fields_in_error(_rejected(**_home(name="́abc")))


def test_ordinary_names_with_marks_and_emoji_still_work():
    for name in ("Café", "é", "🖥️ Desktop", "🚀 Rocket", "書房 PC", "한국어", "Ünïcode"):
        assert DeviceSettingsIn(**_home(name=name)).name


def test_a_name_that_is_nothing_but_invisible_marks_is_refused():
    for name in (CGJ * 3, VS16, f"{CGJ}{VS16}"):
        assert "name" in _fields_in_error(_rejected(**_home(name=name))), repr(name)


def test_the_stored_name_keeps_the_emoji_selector(client):
    response = client.post(URL, json=_home(name="🖥️ Desktop"), headers=WRITE)
    assert response.status_code == 201
    assert response.json()["name"] == "🖥️ Desktop"
