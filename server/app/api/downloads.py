"""Agent installer downloads for the 設定 page.

Built on Windows (deploy/windows/build-agent-installer.ps1) and copied to
`downloads_dir` on the Pi; the newest version is offered.
"""

import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.core.auth import require_user

router = APIRouter(tags=["downloads"])

EXE_TYPE = "application/vnd.microsoft.portable-executable"
INSTALLER = re.compile(r"^DeviceHub-Agent-Setup-(\d+)\.(\d+)\.(\d+)\.exe$")


class InstallerOut(BaseModel):
    available: bool
    version: str | None = None
    file_name: str | None = None
    size_bytes: int | None = None
    url: str | None = None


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
def installer_info(request: Request, _user: Annotated[str, Depends(require_user)]) -> InstallerOut:
    latest = latest_installer(request.app.state.settings.downloads_dir)
    if latest is None:
        return InstallerOut(available=False)
    version, path = latest
    return InstallerOut(
        available=True,
        version=version,
        file_name=path.name,
        size_bytes=path.stat().st_size,
        url="/downloads/agent-installer",
    )


@router.get("/downloads/agent-installer", include_in_schema=False)
def download_installer(request: Request, _user: Annotated[str, Depends(require_user)]):
    latest = latest_installer(request.app.state.settings.downloads_dir)
    if latest is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no agent installer has been uploaded")
    _, path = latest
    return FileResponse(
        path, media_type="application/vnd.microsoft.portable-executable", filename=path.name
    )
