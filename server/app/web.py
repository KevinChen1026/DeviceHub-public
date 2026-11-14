"""Server-rendered dashboard pages.

Every page extends `base.html` (sidebar + content). Pages only render the
frame; device data is fetched by the page's script from the JSON API.
"""

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.core.auth import require_user
from app.models import Device

APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=APP_DIR / "templates")

router = APIRouter(include_in_schema=False)


@dataclass(frozen=True)
class Page:
    key: str  # also the icon name in templates/_icons.html
    path: str
    title: str
    template: str = "placeholder.html"
    # Placeholder pages: what will show up here and what it is waiting for.
    pending: str = ""
    # Left out of the bottom tab bar on small screens, which fits five items.
    wide_only: bool = False


# Sidebar order.
PAGES = (
    Page("overview", "/", "總覽", template="index.html"),
    Page("devices", "/devices", "設備", template="devices.html"),
    Page(
        "tasks",
        "/tasks",
        "任務",
        pending="喚醒、睡眠、關機的執行紀錄會顯示在這裡。等電源控制接進伺服器後開放。",
    ),
    Page(
        "events",
        "/events",
        "事件",
        pending="設備離線、容量超過門檻這類異常會顯示在這裡。等狀態判定完成後開放。",
    ),
    Page(
        "history",
        "/history",
        "歷史",
        pending="CPU、記憶體等指標的歷史圖表會顯示在這裡。等伺服器開始儲存指標後開放。",
        wide_only=True,
    ),
    Page(
        "settings",
        "/settings",
        "設定",
        pending=(
            "設備、通知與資料保存的設定會顯示在這裡。"
            "目前請在 Pi 上用 devicehub-admin 管理設備與 Token。"
        ),
    ),
)


def _add_page(page: Page) -> None:
    def view(request: Request, user: Annotated[str, Depends(require_user)]) -> HTMLResponse:
        context = {"user": user, "page": page, "nav": PAGES, "version": request.app.version}
        return templates.TemplateResponse(request, page.template, context)

    router.add_api_route(
        page.path, view, methods=["GET"], response_class=HTMLResponse, name=page.key
    )


for _page in PAGES:
    _add_page(_page)


_DEVICES = next(page for page in PAGES if page.key == "devices")


@router.get("/devices/{device_id}", response_class=HTMLResponse, name="device")
def device_page(
    device_id: int, request: Request, user: Annotated[str, Depends(require_user)]
) -> HTMLResponse:
    """One device. Lives under 設備 in the sidebar; the title is the device name."""
    with request.app.state.session_factory() as session:
        device = session.get(Device, device_id)
        if device is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        name = device.name
    page = replace(_DEVICES, title=name, template="device.html")
    context = {
        "user": user,
        "page": page,
        "nav": PAGES,
        "version": request.app.version,
        "device_id": device_id,
        "parent": _DEVICES,
    }
    return templates.TemplateResponse(request, page.template, context)


_NOT_FOUND = Page("not_found", "", "找不到頁面", template="404.html")


def render_not_found(request: Request) -> HTMLResponse:
    """The 404 page for dashboard URLs (API and static paths keep JSON / plain 404s).

    Raised before or after authentication alike, so it shows nothing but the
    shell and a way back.
    """
    is_device = request.url.path.startswith("/devices/")
    context = {
        "page": _NOT_FOUND,
        "nav": PAGES,
        "version": request.app.version,
        "heading": "找不到這台設備" if is_device else "找不到這個頁面",
        "detail": (
            "這台設備可能已被移除，或網址中的編號有誤。"
            if is_device
            else "網址可能打錯了，或這一頁已經移到別的地方。"
        ),
        "back": _DEVICES if is_device else PAGES[0],
    }
    return templates.TemplateResponse(request, "404.html", context, status_code=404)
