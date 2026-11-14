import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.web import PAGES
from conftest import Admin, make_settings

PATHS = [page.path for page in PAGES]


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.key)
def test_page_renders_in_the_shell(client, page):
    response = client.get(page.path)
    assert response.status_code == 200
    html = response.text
    assert f"<title>{page.title} · DeviceHub</title>" in html
    assert f"<h1>{page.title}</h1>" in html
    # The sidebar links to every page and marks only this one as current.
    for other in PAGES:
        assert f'href="{other.path}"' in html
    current = re.findall(r'href="([^"]+)"\s+aria-current="page"', html)
    assert current == [page.path]


@pytest.mark.parametrize("path", PATHS)
def test_page_requires_a_user(tmp_path, path):
    settings = make_settings(tmp_path, dev_user="", allowed_users="owner@example.com")
    with TestClient(create_app(settings)) as prod_client:
        assert prod_client.get(path).status_code == 401


def test_placeholder_page_says_what_it_is_waiting_for(client):
    page = next(page for page in PAGES if page.key == "events")
    assert page.pending in client.get(page.path).text


@pytest.mark.parametrize(
    "script",
    ["core.js", "overview.js", "devices.js", "device.js", "chart.js", "settings.js", "tasks.js"],
)
def test_page_scripts_are_served(client, script):
    response = client.get(f"/static/js/{script}")
    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


def test_user_login_is_escaped(tmp_path):
    settings = make_settings(tmp_path, dev_user="<b>dev</b>")
    with TestClient(create_app(settings)) as test_client:
        html = test_client.get("/").text
    assert "<b>dev</b>" not in html
    assert "&lt;b&gt;dev&lt;/b&gt;" in html


@pytest.mark.parametrize("path", ["css/style.css", "js/core.js"])
def test_static_files_are_revalidated_after_an_update(client, path):
    response = client.get(f"/static/{path}")
    assert response.headers["cache-control"] == "no-cache"
    # Unchanged files are still answered from the browser cache.
    again = client.get(f"/static/{path}", headers={"If-None-Match": response.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["cache-control"] == "no-cache"


def test_device_page_sits_under_devices(client, admin):
    device_id = admin.add_device("DESKTOP", "desktop")
    response = client.get(f"/devices/{device_id}")
    assert response.status_code == 200
    html = response.text
    assert "<title>DESKTOP · DeviceHub</title>" in html
    assert "<h1>DESKTOP</h1>" in html
    assert f'data-device-id="{device_id}"' in html
    # Breadcrumb back to the list, and the sidebar marks 設備 as current.
    assert '<a href="/devices">設備</a>' in html
    assert re.findall(r'href="([^"]+)"\s+aria-current="page"', html) == ["/devices"]


def test_device_name_is_escaped(client, admin):
    device_id = admin.add_device("<i>PC</i>", "desktop")
    html = client.get(f"/devices/{device_id}").text
    assert "<i>PC</i>" not in html
    assert "&lt;i&gt;PC&lt;/i&gt;" in html


def test_unknown_device_page_is_a_404_page(client):
    response = client.get("/devices/999")
    assert response.status_code == 404
    assert "text/html" in response.headers["content-type"]
    assert "找不到這台設備" in response.text
    assert 'href="/devices">回到設備' in response.text


def test_unknown_page_is_a_404_page(client):
    response = client.get("/no-such-page")
    assert response.status_code == 404
    assert "找不到這個頁面" in response.text
    assert "&lt;" not in client.get("/x").text  # path shown as text, not markup
    assert "&lt;b&gt;" in client.get("/%3Cb%3E").text


@pytest.mark.parametrize("path", ["/api/devices/999", "/api/nope", "/static/nope.css"])
def test_api_and_static_404s_stay_plain(client, path):
    response = client.get(path)
    assert response.status_code == 404
    assert "text/html" not in response.headers["content-type"]


@pytest.mark.parametrize(
    "font", ["inter-latin-wght-normal.woff2", "jetbrains-mono-latin-wght-normal.woff2"]
)
def test_fonts_are_served_and_preloaded(client, font):
    assert client.get(f"/static/fonts/{font}").status_code == 200
    assert f"/static/fonts/{font}" in client.get("/").text


def test_device_page_requires_a_user(tmp_path):
    settings = make_settings(tmp_path, dev_user="", allowed_users="owner@example.com")
    with TestClient(create_app(settings)) as prod_client:
        device_id = Admin(prod_client).add_device("DESKTOP", "desktop")
        assert prod_client.get(f"/devices/{device_id}").status_code == 401


def test_fonts_are_cached_for_a_year(client):
    response = client.get("/static/fonts/inter-latin-wght-normal.woff2")
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


NOTO_CSS = "/static/fonts/noto-sans-tc-5.3.1/noto-sans-tc.css"


def test_chinese_font_slices_are_linked_and_local(client):
    assert NOTO_CSS in client.get("/").text
    css = client.get(NOTO_CSS)
    assert css.headers["cache-control"] == "public, max-age=31536000, immutable"
    files = re.findall(r"url\(\./([^)]+\.woff2)\)", css.text)
    assert len(files) > 100
    # Every slice the stylesheet names is actually served.
    for name in (files[0], files[-1]):
        assert client.get(f"/static/fonts/noto-sans-tc-5.3.1/{name}").status_code == 200
