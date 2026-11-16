"""Every route is checked for its authentication, found by walking `app.routes`.

A route added later without `require_user` / `require_dashboard_write` /
`require_agent` fails here, without anyone having to remember to list it.
"""

import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount

from app.core.auth import CSRF_HEADER, TAILSCALE_LOGIN_HEADER
from app.main import create_app
from conftest import bearer, make_settings

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
OWNER = "owner@example.com"
STRANGER = "stranger@example.com"

# Public by design, and the only exceptions: the liveness probe and the static
# files (stylesheets, scripts, fonts: no user data).
PUBLIC_PATHS = {"/health"}
PUBLIC_MOUNTS = {"/static"}
AGENT_PREFIX = "/api/agent/"


def _walk(routes):
    """Every APIRoute and Mount, including those inside included routers.

    Newer FastAPI wraps an included router in one object that keeps the
    router's own routes (paths already carry their prefix) in `original_router`.
    """
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _walk(inner.routes)
        else:
            yield route


def _discover(app):
    routes = list(_walk(app.routes))
    api = [r for r in routes if isinstance(r, APIRoute)]
    mounts = [r for r in routes if isinstance(r, Mount)]
    unknown = [r for r in routes if not isinstance(r, APIRoute | Mount)]
    assert not unknown, f"routes this test does not understand: {unknown}"
    return api, mounts


def _cases(app):
    """(method, path) of every API route, with path parameters filled in."""
    api, _ = _discover(app)
    seen = []
    for route in api:
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            seen.append((method, re.sub(r"\{[^}]+\}", "1", route.path)))
    return seen


# Built once from an app that is never started: only the route table is read.
_ROUTE_TABLE = _cases(create_app(make_settings(Path("unused"))))

USER_WRITES = [
    case
    for case in _ROUTE_TABLE
    if case[0] in WRITE_METHODS and not case[1].startswith(AGENT_PREFIX)
]
USER_READS = [
    case
    for case in _ROUTE_TABLE
    if case[0] == "GET" and not case[1].startswith(AGENT_PREFIX) and case[1] not in PUBLIC_PATHS
]
AGENT_ROUTES = [case for case in _ROUTE_TABLE if case[1].startswith(AGENT_PREFIX)]


@pytest.fixture
def prod_client(tmp_path):
    """No DEV_USER: identity comes from the Tailscale header, allow-list of one."""
    settings = make_settings(tmp_path, dev_user="", allowed_users=OWNER)
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def _send(client, method, path, headers=None):
    return client.request(method, path, headers=headers or {}, json={})


def test_route_table_is_what_the_cases_assume():
    """If routing changes shape (no routes found), fail instead of passing empty."""
    assert len(USER_WRITES) >= 8
    assert len(USER_READS) >= 15
    assert {path for _, path in AGENT_ROUTES} == {
        "/api/agent/heartbeat",
        "/api/agent/revoke",
        "/api/agent/whoami",
    }


def test_only_the_known_public_routes_exist(tmp_path):
    api, mounts = _discover(create_app(make_settings(tmp_path)))
    assert {m.path for m in mounts} == PUBLIC_MOUNTS
    assert {r.path for r in api if r.path in PUBLIC_PATHS} == PUBLIC_PATHS
    # Public means read-only: nothing that changes state is open.
    for route in api:
        if route.path in PUBLIC_PATHS:
            assert route.methods <= {"GET", "HEAD"}


@pytest.mark.parametrize(("method", "path"), USER_WRITES)
def test_write_route_without_the_request_header_is_refused(prod_client, method, path):
    headers = {TAILSCALE_LOGIN_HEADER: OWNER}
    assert _send(prod_client, method, path, headers).status_code == 403


@pytest.mark.parametrize(("method", "path"), USER_WRITES)
def test_write_route_for_a_user_outside_the_allow_list_is_refused(prod_client, method, path):
    headers = {TAILSCALE_LOGIN_HEADER: STRANGER, CSRF_HEADER: "1"}
    assert _send(prod_client, method, path, headers).status_code == 403


@pytest.mark.parametrize(("method", "path"), USER_WRITES)
def test_write_route_without_any_identity_is_unauthorized(prod_client, method, path):
    assert _send(prod_client, method, path, {CSRF_HEADER: "1"}).status_code == 401


@pytest.mark.parametrize(("method", "path"), USER_WRITES)
def test_write_route_checks_pass_for_the_allowed_user(prod_client, method, path):
    """Guards the three tests above against refusing for some other reason."""
    headers = {TAILSCALE_LOGIN_HEADER: OWNER, CSRF_HEADER: "1"}
    assert _send(prod_client, method, path, headers).status_code not in (401, 403)


@pytest.mark.parametrize(("method", "path"), USER_READS)
def test_read_route_without_identity_is_unauthorized(prod_client, method, path):
    assert _send(prod_client, method, path).status_code == 401


@pytest.mark.parametrize(("method", "path"), USER_READS)
def test_read_route_for_a_user_outside_the_allow_list_is_refused(prod_client, method, path):
    headers = {TAILSCALE_LOGIN_HEADER: STRANGER}
    assert _send(prod_client, method, path, headers).status_code == 403


@pytest.mark.parametrize(("method", "path"), USER_READS)
def test_read_route_passes_for_the_allowed_user(prod_client, method, path):
    headers = {TAILSCALE_LOGIN_HEADER: OWNER}
    assert _send(prod_client, method, path, headers).status_code not in (401, 403)


@pytest.mark.parametrize(("method", "path"), AGENT_ROUTES)
def test_agent_route_without_a_bearer_token_is_unauthorized(prod_client, method, path):
    assert _send(prod_client, method, path).status_code == 401


@pytest.mark.parametrize(("method", "path"), AGENT_ROUTES)
@pytest.mark.parametrize(
    "headers",
    [
        bearer("dh_not-a-real-token"),
        {"Authorization": "Bearer "},
        {"Authorization": "Basic abc"},
        {"Authorization": "dh_token-without-scheme"},
    ],
)
def test_agent_route_with_an_invalid_token_is_unauthorized(prod_client, method, path, headers):
    assert _send(prod_client, method, path, headers).status_code == 401


@pytest.mark.parametrize(("method", "path"), AGENT_ROUTES)
def test_agent_route_does_not_accept_a_user_identity(prod_client, method, path):
    headers = {TAILSCALE_LOGIN_HEADER: OWNER, CSRF_HEADER: "1"}
    assert _send(prod_client, method, path, headers).status_code == 401


def test_dev_user_does_not_open_agent_routes(client):
    """The DEV_USER bypass is for the dashboard only (the default `client` has it)."""
    assert client.get("/api/agent/whoami").status_code == 401
