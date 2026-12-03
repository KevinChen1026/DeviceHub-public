"""Agent installer downloads for the 設定 page.

Built on Windows (deploy/windows/build-agent-installer.ps1) and copied to
`downloads_dir` on the Pi; the newest version is offered.
"""

import asyncio
import hashlib
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.core.auth import require_user

router = APIRouter(tags=["downloads"])

EXE_TYPE = "application/vnd.microsoft.portable-executable"
INSTALLER = re.compile(r"^DeviceHub-Agent-Setup-(\d+)\.(\d+)\.(\d+)\.exe$")
_CHUNK = 1024 * 1024


class InstallerOut(BaseModel):
    available: bool
    version: str | None = None
    file_name: str | None = None
    size_bytes: int | None = None
    # SHA-256 of the file, lowercase hex, so the download can be checked.
    sha256: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class _Described:
    version: str
    path: Path
    size: int
    sha256: str


class _HashCache:
    """SHA-256 of installer files, by (path, size, mtime).

    Hashing ~30 MB on the Pi takes a noticeable fraction of a second, so it is
    done once per file version, in a worker thread. The size and mtime are
    read from the same open handle the hash is computed from, so a file
    replaced meanwhile (uploads are renamed into place) cannot be cached under
    the other file's key. Only the newest few files are remembered.
    """

    KEEP = 4

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._known: dict[tuple[str, int, int], str] = {}
        # How many files were actually read; for tests.
        self.computed = 0

    def describe(self, version: str, path: Path) -> _Described:
        """Blocking: call from a worker thread."""
        # One at a time: a second request for the same file waits for the
        # first one's result instead of reading the file again.
        with self._lock, path.open("rb") as handle:
            info = os.fstat(handle.fileno())
            key = (str(path), info.st_size, info.st_mtime_ns)
            digest = self._known.get(key)
            if digest is None:
                hasher = hashlib.sha256()
                while chunk := handle.read(_CHUNK):
                    hasher.update(chunk)
                digest = hasher.hexdigest()
                self.computed += 1
                self._known[key] = digest
                while len(self._known) > self.KEEP:
                    del self._known[next(iter(self._known))]
            return _Described(version, path, info.st_size, digest)


HASHES = _HashCache()


def _describe_latest(directory: Path) -> _Described | None:
    """The newest installer with its size and hash. Blocking."""
    for _ in range(2):
        latest = latest_installer(directory)
        if latest is None:
            return None
        try:
            return HASHES.describe(*latest)
        except FileNotFoundError:
            continue  # replaced or removed between listing and opening it
    return None


def latest_installer(directory: Path) -> tuple[str, Path] | None:
    """(version, path) of the highest-versioned installer, or None."""
    if not directory.is_dir():
        return None
    found = []
    for path in directory.iterdir():
        match = INSTALLER.match(path.name)
        if match and path.is_file():
            found.append((tuple(int(part) for part in match.groups()), path))
    if not found:
        return None
    version, path = max(found)
    return ".".join(map(str, version)), path


@router.get("/api/settings/agent-installer", response_model=InstallerOut)
async def installer_info(
    request: Request, _user: Annotated[str, Depends(require_user)]
) -> InstallerOut:
    """The newest installer: version, size and SHA-256. The file is read (in a
    worker thread, never on the event loop) only when it is new or changed."""
    latest = await asyncio.to_thread(_describe_latest, request.app.state.settings.downloads_dir)
    if latest is None:
        return InstallerOut(available=False)
    return InstallerOut(
        available=True,
        version=latest.version,
        file_name=latest.path.name,
        size_bytes=latest.size,
        sha256=latest.sha256,
        url="/downloads/agent-installer",
    )


@router.get("/downloads/agent-installer", include_in_schema=False)
def download_installer(request: Request, _user: Annotated[str, Depends(require_user)]):
    latest = latest_installer(request.app.state.settings.downloads_dir)
    if latest is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no agent installer has been uploaded")
    _, path = latest
    try:
        # Stat here: FileResponse would do it while sending, where a file
        # replaced or removed since the listing is a 500.
        stat_result = path.stat()
    except OSError:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "no agent installer has been uploaded"
        ) from None
    return FileResponse(
        path,
        media_type="application/vnd.microsoft.portable-executable",
        filename=path.name,
        stat_result=stat_result,
    )
