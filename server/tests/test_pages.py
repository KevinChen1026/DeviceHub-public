import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.web import PAGES
from conftest import make_settings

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
    page = next(page for page in PAGES if page.key == "tasks")
    assert page.pending in client.get(page.path).text


@pytest.mark.parametrize("script", ["core.js", "overview.js", "devices.js"])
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
