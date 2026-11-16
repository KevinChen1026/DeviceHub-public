"""Device names: no hidden characters, NFC, and unique regardless of case."""

import pytest

from app import cli
from app.schemas.settings import name_key, name_problem, normalize_name
from conftest import full_settings

URL = "/api/settings/devices"
WRITE = {"X-DeviceHub-Request": "1"}


def _remote(name: str, **overrides) -> dict:
    body = {
        "name": name,
        "device_type": "laptop",
        "network_location": "remote",
        "tailscale_address": "laptop.tail1234.ts.net",
    }
    body.update(overrides)
    return body


@pytest.mark.parametrize(
    "name",
    [
        "DESK\nTOP",  # line break inside (surrounding ones are stripped)
        "DESK\rTOP",
        "DESK\tTOP",  # control character
        "DESK\x00TOP",
        "DESK​TOP",  # zero-width space
        "DESK‍TOP",  # zero-width joiner
        "DESK⁠TOP",  # word joiner
        "﻿DESKTOP",  # byte order mark (not whitespace, so not stripped)
        "DESK‮TOP",  # right-to-left override
        "DESK­TOP",  # soft hyphen
        "DESK TOP",  # line separator
        "DESK TOP",  # paragraph separator
        "DESKTOP",  # private use
        "DESKㅤTOP",  # Hangul filler, renders as nothing
    ],
)
def test_names_with_hidden_characters_are_refused(client, name):
    response = client.post(URL, json=_remote(name), headers=WRITE)
    assert response.status_code == 422, name
    assert "名稱不能包含" in response.text
    assert client.get(URL).json()["devices"] == []


@pytest.mark.parametrize(
    "name",
    ["書房電腦", "Kevin 的筆電", "café", "ノートPC", "PC-01_(test)", "Ｄｅｓｋ", "PC 🖥️"],
)
def test_ordinary_names_are_kept(client, name):
    response = client.post(URL, json=_remote(name), headers=WRITE)
    assert response.status_code == 201, response.text
    assert response.json()["name"] == name


def test_names_are_stripped_and_nfc_normalised(client):
    decomposed = "  café \n"
    response = client.post(URL, json=_remote(decomposed), headers=WRITE)
    assert response.json()["name"] == "café"
    # The precomposed spelling is the same name.
    again = client.post(URL, json=_remote("CAFÉ"), headers=WRITE)
    assert again.status_code == 409


@pytest.mark.parametrize(
    ("first", "second"),
    [("Desktop", "desktop"), ("DESKTOP", " desktop "), ("Straße", "STRASSE"), ("書房PC", "書房pc")],
)
def test_names_that_differ_only_in_case_are_duplicates(client, first, second):
    assert client.post(URL, json=_remote(first), headers=WRITE).status_code == 201
    response = client.post(URL, json=_remote(second), headers=WRITE)
    assert response.status_code == 409
    assert response.json()["detail"] == f"已經有同名的設備「{first}」（名稱不分大小寫）"


def test_chinese_names_that_differ_are_not_duplicates(client):
    assert client.post(URL, json=_remote("書房電腦"), headers=WRITE).status_code == 201
    assert client.post(URL, json=_remote("客廳電腦"), headers=WRITE).status_code == 201


def test_renaming_into_a_case_duplicate_is_refused(client):
    client.post(URL, json=_remote("Desktop"), headers=WRITE)
    other = client.post(URL, json=_remote("Laptop"), headers=WRITE).json()
    response = client.put(
        f"{URL}/{other['id']}", json=full_settings(_remote("DESKTOP")), headers=WRITE
    )
    assert response.status_code == 409
    assert "Desktop" in response.json()["detail"]
    names = sorted(d["name"] for d in client.get(URL).json()["devices"])
    assert names == ["Desktop", "Laptop"]


def test_a_device_may_change_the_case_of_its_own_name(client):
    device = client.post(URL, json=_remote("Desktop"), headers=WRITE).json()
    response = client.put(
        f"{URL}/{device['id']}", json=full_settings(_remote("DESKTOP")), headers=WRITE
    )
    assert response.status_code == 200
    assert response.json()["name"] == "DESKTOP"


def test_devices_that_already_clash_can_still_be_edited(client, admin):
    # Added before the rule (or directly in the database): left alone.
    first = admin.add_device("Desktop", network_location="remote")
    second = admin.add_device("desktop", network_location="remote")
    for device_id, name in ((first, "Desktop"), (second, "desktop")):
        body = full_settings(_remote(name, probe_port=22, enabled=False))
        response = client.put(f"{URL}/{device_id}", json=body, headers=WRITE)
        assert response.status_code == 200, response.text
        assert response.json()["probe_port"] == 22
    # A third one cannot join them, and neither may be renamed onto a third.
    assert client.post(URL, json=_remote("DESKTOP"), headers=WRITE).status_code == 409
    client.post(URL, json=_remote("Laptop"), headers=WRITE)
    body = full_settings(_remote("LAPTOP"))
    assert client.put(f"{URL}/{first}", json=body, headers=WRITE).status_code == 409


def test_the_cli_refuses_case_duplicates_and_hidden_characters(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DEVICEHUB_DB_PATH", str(tmp_path / "cli.db"))
    base = ["--type", "laptop", "--location", "remote", "--tailscale", "pc.tail1234.ts.net"]
    assert cli.main(["add-device", "Desktop", *base]) == 0
    capsys.readouterr()

    assert cli.main(["add-device", "DESKTOP", *base]) == 1
    assert "'Desktop' already exists" in capsys.readouterr().err

    assert cli.main(["add-device", "PC​2", *base]) == 1
    assert "名稱不能包含" in capsys.readouterr().err


def test_helpers():
    assert normalize_name(" é ") == "é"
    assert name_key("ΣΊΣΥΦΟΣ") == name_key("σίσυφος")
    assert name_problem("a\nb") == "名稱不能包含換行"
    assert name_problem("書房電腦") is None
