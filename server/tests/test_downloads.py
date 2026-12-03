import asyncio
import hashlib
import os

from fastapi.testclient import TestClient

from app.api import downloads
from app.main import create_app
from conftest import make_settings


def _client(tmp_path, **overrides):
    return TestClient(
        create_app(make_settings(tmp_path, downloads_dir=tmp_path / "dl", **overrides))
    )


def test_no_installer_yet(tmp_path):
    with _client(tmp_path) as client:
        assert client.get("/api/settings/agent-installer").json() == {
            "available": False, "version": None, "file_name": None, "size_bytes": None,
            "sha256": None, "url": None,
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


def test_the_installer_hash_and_size_are_offered(tmp_path):
    folder = tmp_path / "dl"
    folder.mkdir()
    content = os.urandom(3 * 1024 * 1024 + 17)  # more than one read chunk
    (folder / "DeviceHub-Agent-Setup-1.2.3.exe").write_bytes(content)
    with _client(tmp_path) as client:
        info = client.get("/api/settings/agent-installer").json()
    assert info["sha256"] == hashlib.sha256(content).hexdigest()
    assert info["size_bytes"] == len(content)
    assert info["sha256"] == info["sha256"].lower() and len(info["sha256"]) == 64


def test_the_hash_is_computed_once_per_file_version(tmp_path):
    folder = tmp_path / "dl"
    folder.mkdir()
    path = folder / "DeviceHub-Agent-Setup-1.0.0.exe"
    path.write_bytes(b"first build")
    with _client(tmp_path) as client:
        before = downloads.HASHES.computed
        first = client.get("/api/settings/agent-installer").json()["sha256"]
        assert client.get("/api/settings/agent-installer").json()["sha256"] == first
        assert downloads.HASHES.computed == before + 1

        # Rebuilt under the same name and size: the new mtime makes it a new file.
        path.write_bytes(b"other build")
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
        second = client.get("/api/settings/agent-installer").json()["sha256"]
        assert second == hashlib.sha256(b"other build").hexdigest() != first
        assert downloads.HASHES.computed == before + 2

        # A newer version replaces it as the one offered.
        (folder / "DeviceHub-Agent-Setup-1.1.0.exe").write_bytes(b"newer")
        info = client.get("/api/settings/agent-installer").json()
        assert (info["version"], info["sha256"]) == ("1.1.0", hashlib.sha256(b"newer").hexdigest())


def test_the_hash_is_computed_off_the_event_loop(tmp_path, monkeypatch):
    folder = tmp_path / "dl"
    folder.mkdir()
    (folder / "DeviceHub-Agent-Setup-1.0.0.exe").write_bytes(b"x")
    seen = []
    real = downloads.HASHES.describe

    def spy(*args):
        try:
            asyncio.get_running_loop()
            seen.append("event loop")
        except RuntimeError:
            seen.append("worker thread")
        return real(*args)

    monkeypatch.setattr(downloads.HASHES, "describe", spy)
    with _client(tmp_path) as client:
        assert client.get("/api/settings/agent-installer").json()["available"] is True
    assert seen == ["worker thread"]


def test_an_installer_removed_after_listing_is_a_404_not_a_500(tmp_path, monkeypatch):
    folder = tmp_path / "dl"
    folder.mkdir()
    gone = folder / "DeviceHub-Agent-Setup-1.0.0.exe"  # never written
    monkeypatch.setattr(downloads, "latest_installer", lambda _dir: ("1.0.0", gone))
    with _client(tmp_path) as client:
        response = client.get("/downloads/agent-installer")
    assert response.status_code == 404


def test_an_installer_removed_while_being_described_is_not_offered(tmp_path, monkeypatch):
    folder = tmp_path / "dl"
    folder.mkdir()
    (folder / "DeviceHub-Agent-Setup-1.0.0.exe").write_bytes(b"x")

    def vanished(*_args):
        raise FileNotFoundError

    monkeypatch.setattr(downloads.HASHES, "describe", vanished)
    with _client(tmp_path) as client:
        assert client.get("/api/settings/agent-installer").json()["available"] is False
