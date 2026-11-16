from fastapi.testclient import TestClient

from app.main import create_app
from conftest import make_settings


def _client(tmp_path, **overrides):
    return TestClient(
        create_app(make_settings(tmp_path, downloads_dir=tmp_path / "dl", **overrides))
    )


def test_no_installer_yet(tmp_path):
    with _client(tmp_path) as client:
        assert client.get("/api/settings/agent-installer").json() == {
            "available": False, "version": None, "file_name": None, "size_bytes": None, "url": None,
        }  # fmt: skip
        assert client.get("/downloads/agent-installer").status_code == 404


def test_newest_installer_is_offered(tmp_path):
    folder = tmp_path / "dl"
    folder.mkdir()
    (folder / "DeviceHub-Agent-Setup-0.2.0.exe").write_bytes(b"old")
    (folder / "DeviceHub-Agent-Setup-0.10.0.exe").write_bytes(b"newest")
    (folder / "notes.txt").write_text("ignored")
    with _client(tmp_path) as client:
        info = client.get("/api/settings/agent-installer").json()
        assert (info["version"], info["size_bytes"]) == ("0.10.0", 6)
        response = client.get(info["url"])
        assert response.content == b"newest"
        assert "DeviceHub-Agent-Setup-0.10.0.exe" in response.headers["content-disposition"]


def test_downloads_need_a_user(tmp_path):
    with _client(tmp_path, dev_user="", allowed_users="owner@example.com") as client:
        assert client.get("/downloads/agent-installer").status_code == 401
        assert client.get("/api/settings/agent-installer").status_code == 401


def test_half_uploaded_and_oddly_named_files_are_never_offered(tmp_path):
    folder = tmp_path / "dl"
    folder.mkdir()
    (folder / "DeviceHub-Agent-Setup-0.9.0.exe").write_bytes(b"done")
    for name in (
        "DeviceHub-Agent-Setup-0.10.0.exe.part",
        "DeviceHub-Agent-Setup-0.10.0.part",
        "DeviceHub-Agent-Setup-1.0.exe",
        "DeviceHub-Agent-Setup-1.0.0.exe.tmp",
        "xDeviceHub-Agent-Setup-2.0.0.exe",
        "DeviceHub-Agent-Setup-3.0.0-rc1.exe",
    ):
        (folder / name).write_bytes(b"incomplete")
    (folder / "DeviceHub-Agent-Setup-4.0.0.exe").mkdir()
    with _client(tmp_path) as client:
        info = client.get("/api/settings/agent-installer").json()
        assert info["version"] == "0.9.0"
        assert client.get(info["url"]).content == b"done"


def test_versions_compare_as_numbers_not_text(tmp_path):
    folder = tmp_path / "dl"
    folder.mkdir()
    for version in ("0.9.0", "0.10.0", "0.9.10"):
        (folder / f"DeviceHub-Agent-Setup-{version}.exe").write_bytes(b"x")
    with _client(tmp_path) as client:
        assert client.get("/api/settings/agent-installer").json()["version"] == "0.10.0"
