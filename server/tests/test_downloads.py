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
