import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.auth import TAILSCALE_LOGIN_HEADER
from app.main import create_app
from conftest import make_settings


@pytest.fixture
def prod_client(tmp_path):
    """No DEV_USER: identity must come from the Tailscale header."""
    settings = make_settings(tmp_path, dev_user="", allowed_users="Owner@Example.com")
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.mark.parametrize(
    "path", ["/", "/api/devices", "/api/devices/1/metrics", "/api/devices/1/disks"]
)
def test_request_without_identity_is_rejected(prod_client, path):
    assert prod_client.get(path).status_code == 401


@pytest.mark.parametrize("path", ["/", "/api/devices"])
def test_user_outside_the_allow_list_is_rejected(prod_client, path):
    response = prod_client.get(path, headers={TAILSCALE_LOGIN_HEADER: "stranger@example.com"})
    assert response.status_code == 403


@pytest.mark.parametrize("path", ["/", "/api/devices"])
def test_allowed_user_is_accepted_case_insensitively(prod_client, path):
    response = prod_client.get(path, headers={TAILSCALE_LOGIN_HEADER: "owner@example.com"})
    assert response.status_code == 200


def test_empty_allow_list_denies_everyone(tmp_path):
    settings = make_settings(tmp_path, dev_user="", allowed_users="")
    with TestClient(create_app(settings)) as test_client:
        response = test_client.get(
            "/api/devices", headers={TAILSCALE_LOGIN_HEADER: "owner@example.com"}
        )
    assert response.status_code == 403


def test_dev_user_is_used_when_no_header_is_present(client):
    assert client.get("/api/devices").status_code == 200
    assert "dev@example.com" in client.get("/").text


def test_dev_user_is_refused_on_a_non_loopback_host(tmp_path):
    settings = Settings(_env_file=None, db_path=tmp_path / "x.db", dev_user="me", host="0.0.0.0")
    with pytest.raises(RuntimeError, match="DEV_USER"):
        create_app(settings)
