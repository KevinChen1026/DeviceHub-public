"""Request limits, security headers and the CSP, validation errors, the dev
user bypass, the loopback-only rule, agent tokens of agentless devices, and
startup failures (code review 2026-11: P2-4, P2-12..P2-15)."""

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.config import Settings, is_loopback
from app.core import dblock
from app.core.http import CONTENT_SECURITY_POLICY
from app.main import create_app
from app.web import APP_DIR, PAGES
from conftest import bearer, heartbeat_body, make_settings

HEARTBEAT = "/api/agent/heartbeat"
WRITE = {"X-DeviceHub-Request": "1"}
STATIC = APP_DIR / "static"
# TestClient's base URL: what the page's own origin looks like in these tests.
SELF_ORIGIN = "http://testserver"


# ---------- security headers and the CSP ----------


def test_every_response_carries_the_security_headers(client):
    for path in ("/", "/api/devices", "/static/css/style.css", "/no-such-page", "/health"):
        headers = client.get(path).headers
        assert headers["Content-Security-Policy"] == CONTENT_SECURITY_POLICY, path
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "same-origin"


def test_policy_forbids_framing_and_inline_code():
    directives = dict(d.split(" ", 1) for d in CONTENT_SECURITY_POLICY.split("; "))
    assert directives["frame-ancestors"] == "'none'"
    assert directives["default-src"] == "'none'"
    for name in ("script-src", "style-src"):
        assert directives[name] == "'self'"


class _Audit(HTMLParser):
    """Collects whatever in a page the CSP would block."""

    def __init__(self) -> None:
        super().__init__()
        self.problems: list[str] = []
        self.scripts: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        for name, value in attrs.items():
            if name.startswith("on"):
                self.problems.append(f"<{tag} {name}=...> inline event handler")
            if name == "style":
                self.problems.append(f"<{tag} style=...> inline style attribute")
            if name in ("href", "src", "action") and value:
                # url_for() writes absolute URLs to this same server.
                local = value.removeprefix(SELF_ORIGIN)
                if re.match(r"^\s*(javascript|data|blob):", local, re.I) or re.match(
                    r"^\s*(https?:)?//", local
                ):
                    self.problems.append(f"<{tag} {name}={value!r}> not same-origin")
        if tag == "style":
            self.problems.append("<style> element")
        if tag == "script":
            self._in_script = True
            if not attrs.get("src"):
                self.problems.append("<script> without src")
            else:
                self.scripts.append(attrs["src"])
        if tag in ("iframe", "object", "embed", "base"):
            self.problems.append(f"<{tag}>")

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script and data.strip():
            self.problems.append("inline script content")


def _page_paths(client, admin) -> list[str]:
    device_id = admin.add_device("LAPTOP")
    return [page.path for page in PAGES] + [f"/devices/{device_id}", "/no-such-page"]


def test_no_page_uses_anything_the_policy_blocks(client, admin):
    for path in _page_paths(client, admin):
        response = client.get(path)
        assert response.status_code == (404 if path == "/no-such-page" else 200), path
        assert "text/html" in response.headers["content-type"]
        audit = _Audit()
        audit.feed(response.text)
        assert audit.problems == [], path
        # Every script the page loads is served from here.
        for src in audit.scripts:
            assert src.removeprefix(SELF_ORIGIN).startswith("/static/")
            assert client.get(src).status_code == 200


# What a script could do that `script-src 'self'` / `style-src 'self'` blocks.
# Setting element.style properties (CSSOM) is not among them.
_BLOCKED_IN_JS = re.compile(
    r"""setAttribute\(\s*["']style|\.cssText|innerHTML|outerHTML|insertAdjacentHTML|"""
    r"""document\.write|\beval\(|new\s+Function|createElement\(\s*["']style|insertRule|"""
    r"""set(?:Timeout|Interval)\(\s*["'`]|\bstyle\s*:|["'`](?:javascript|data|blob):"""
)


def test_scripts_do_nothing_the_policy_blocks():
    files = sorted((STATIC / "js").rglob("*.js"))
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        found = [m.group(0) for m in _BLOCKED_IN_JS.finditer(text)]
        assert found == [], path.name
        # Nothing is fetched from, or imported from, another origin.
        urls = re.findall(r"https?://[^\s\"'`)]+", text)
        assert all(u.startswith("http://www.w3.org/") for u in urls), (path.name, urls)


def test_stylesheets_load_nothing_from_elsewhere():
    for path in sorted(STATIC.rglob("*.css")):
        text = path.read_text(encoding="utf-8")
        assert "@import" not in text, path.name
        for url in re.findall(r"url\(\s*['\"]?([^'\")]+)", text):
            assert not re.match(r"^(data|blob|https?):|^//", url), (path.name, url)
            assert (path.parent / url).resolve().is_file(), (path.name, url)


def test_api_docs_are_not_served(client):
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert client.get(path).status_code == 404, path


# ---------- request body limit ----------


def test_body_over_the_limit_is_refused_before_authentication(client):
    body = b"x" * (64 * 1024 + 1)
    response = client.post(HEARTBEAT, content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert response.headers["X-Frame-Options"] == "DENY"


def test_chunked_body_over_the_limit_is_cut_off(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP"))

    def chunks():
        for _ in range(64):
            yield b" " * 4096

    response = client.post(
        HEARTBEAT,
        content=chunks(),
        headers={**bearer(token), "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    # The body was cut off, so the connection cannot carry another request.
    assert response.headers["Connection"] == "close"


def test_declared_oversize_body_closes_the_connection(client):
    response = client.post(HEARTBEAT, content=b"x" * (64 * 1024 + 1))
    assert response.status_code == 413
    assert response.headers["Connection"] == "close"


def test_negative_content_length_is_a_400(client):
    response = client.post(HEARTBEAT, content=b"{}", headers={"Content-Length": "-1"})
    assert response.status_code == 400
    assert response.headers["Connection"] == "close"


def test_largest_legitimate_heartbeat_fits(client, admin):
    """32 disks, every string at its length limit, CJK and \\u-escaped."""
    token = admin.issue_token(admin.add_device("LAPTOP"))
    disk = {"mount": "磁" * 255, "used_bytes": 2**59, "total_bytes": 2**60}
    payload = heartbeat_body(
        agent_version="9" * 32,
        hostname="主" * 255,
        os_name="系" * 64,
        os_version="版" * 128,
    )
    payload["metrics"].update(
        disks=[disk] * 32,
        net_rx_bps=1e15,
        net_tx_bps=1e15,
        cpu_temp_c=-99.5,
        disk_write_bps=1e15,
    )
    body = json.dumps(payload).encode()  # ensure_ascii: the largest encoding
    assert len(body) < client.app.state.settings.max_body_bytes

    response = client.post(
        HEARTBEAT, content=body, headers={**bearer(token), "Content-Type": "application/json"}
    )
    assert response.status_code == 200, response.text


def test_the_limit_is_a_setting(tmp_path):
    settings = make_settings(tmp_path, max_body_bytes=2048)
    with TestClient(create_app(settings)) as small:
        response = small.post(HEARTBEAT, content=b"{" + b" " * 3000 + b"}")
    assert response.status_code == 413


# ---------- validation errors ----------


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_number_in_a_rejected_body_is_a_422(client, value):
    body = (
        '{"name": "X", "device_type": "laptop", "network_location": "home", '
        f'"lan_ip": "192.168.0.9", "probe_port": {value}, "extra": [{value}]}}'
    )
    response = client.post(
        "/api/settings/devices",
        content=body,
        headers={**WRITE, "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail
    assert any(err["loc"][-1] == "probe_port" for err in detail)


def test_whole_body_non_finite_is_a_422(client, admin):
    token = admin.issue_token(admin.add_device("LAPTOP"))
    response = client.post(
        HEARTBEAT, content="NaN", headers={**bearer(token), "Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["input"] == "nan"


# ---------- the dev user bypass ----------


@pytest.mark.parametrize(
    "header",
    [
        {"X-Forwarded-For": "100.64.0.7"},
        {"X-Forwarded-Proto": "https"},
        {"Tailscale-Headers-Info": "https://tailscale.com/s/serve-headers"},
        {"Tailscale-User-Login": ""},
        {"Forwarded": "for=100.64.0.7"},
    ],
)
def test_dev_user_does_not_apply_to_proxied_requests(client, header, caplog):
    assert client.get("/api/devices", headers=header).status_code == 401
    assert client.get("/", headers=header).status_code == 401
    assert "DEV_USER bypass refused" in caplog.text


def test_dev_user_still_works_for_direct_requests(client):
    response = client.get("/api/devices")
    assert response.status_code == 200
    assert isinstance(response.json()["devices"], list)


@pytest.mark.parametrize("value", [" me@example.com ", "\tme@example.com\n"])
def test_dev_user_is_stripped(value):
    assert Settings(_env_file=None, dev_user=value).dev_user == "me@example.com"
    # A blank value stays "not set": it must not become a user named " ".
    assert Settings(_env_file=None, dev_user="   ").dev_user == ""


def test_stripped_dev_user_is_the_identity(tmp_path):
    settings = make_settings(tmp_path, dev_user="  me@example.com ")
    with TestClient(create_app(settings)) as stripped:
        assert stripped.get("/api/devices").status_code == 200


# ---------- the CSRF check on dashboard writes ----------


@pytest.mark.parametrize("site", ["same-site", "cross-site", "", "bogus", "Same-Origin", "none, x"])
def test_writes_with_a_foreign_sec_fetch_site_are_refused(client, site):
    headers = {**WRITE, "Sec-Fetch-Site": site}
    response = client.post("/api/settings/devices", json={}, headers=headers)
    assert response.status_code == 403, site
    assert client.get("/api/settings/devices").json()["devices"] == []


@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_writes_from_the_dashboard_itself_pass_the_csrf_check(client, site):
    # An empty body is then refused for its content (422), not for its origin.
    headers = {**WRITE, "Sec-Fetch-Site": site}
    assert client.post("/api/settings/devices", json={}, headers=headers).status_code == 422


def test_tailscale_identity_still_works_with_proxy_headers(tmp_path):
    settings = make_settings(tmp_path, dev_user="", allowed_users="owner@example.com")
    headers = {"Tailscale-User-Login": "owner@example.com", "X-Forwarded-For": "100.64.0.7"}
    with TestClient(create_app(settings)) as prod:
        assert prod.get("/api/devices", headers=headers).status_code == 200


# ---------- loopback only ----------


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.0.10", "100.64.0.1", "pi.local"])
@pytest.mark.parametrize("dev_user", ["", "me"])
def test_non_loopback_host_is_refused(tmp_path, host, dev_user):
    settings = Settings(_env_file=None, db_path=tmp_path / "x.db", dev_user=dev_user, host=host)
    with pytest.raises(RuntimeError, match="not a loopback address"):
        create_app(settings)


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.1.1", "::1", "[::1]", "localhost"])
def test_loopback_hosts_are_accepted(host):
    assert is_loopback(host)
    Settings(_env_file=None, host=host).check()


# ---------- agent tokens of devices that have no agent ----------


def test_token_stops_working_when_the_device_becomes_the_server(client, admin):
    device_id = admin.add_device("PI", "raspberry_pi")
    token = admin.issue_token(device_id)
    assert client.post(HEARTBEAT, json=heartbeat_body(), headers=bearer(token)).status_code == 200

    with client.app.state.session_factory.begin() as session:
        from app.models import Device

        session.get(Device, device_id).is_server = True

    response = client.post(HEARTBEAT, json=heartbeat_body(), headers=bearer(token))
    assert response.status_code == 403
    assert "agent" in response.json()["detail"]
    assert client.get("/api/agent/whoami", headers=bearer(token)).status_code == 403


def test_token_of_an_agentless_device_is_refused(client, admin, caplog):
    token = admin.issue_token(admin.add_device("NAS", "nas"))

    response = client.post(HEARTBEAT, json=heartbeat_body(), headers=bearer(token))

    assert response.status_code == 403
    assert "has no agent" in caplog.text
    device = client.get("/api/devices").json()["devices"][0]
    assert device["last_seen_at"] is None


# ---------- startup failures ----------


def test_failed_startup_releases_the_lock_and_the_engine(tmp_path, monkeypatch):
    disposed = []
    real_make_engine = main_module.make_engine

    def make_engine(url):
        engine = real_make_engine(url)
        real_dispose = engine.dispose
        engine.dispose = lambda *a, **k: (disposed.append(True), real_dispose(*a, **k))
        return engine

    class BrokenStore:
        def load(self, _session_factory):
            raise RuntimeError("cannot load state")

    monkeypatch.setattr(main_module, "make_engine", make_engine)
    monkeypatch.setattr(main_module, "StateStore", BrokenStore)
    settings = make_settings(tmp_path)

    with pytest.raises(RuntimeError, match="cannot load state"), TestClient(create_app(settings)):
        pass

    assert disposed == [True]
    # The lock is free again: a restart (or a restore) is not refused.
    dblock.release(dblock.acquire(settings.db_path))


def test_shutdown_flushes_before_waiting_for_a_backup(tmp_path):
    order = []
    with TestClient(create_app(make_settings(tmp_path))) as test_client:
        state = test_client.app.state
        real_flush, real_wait = state.store.flush, state.backups.wait
        state.store.flush = lambda *a, **k: (order.append("flush"), real_flush(*a, **k))[1]
        state.backups.wait = lambda *a, **k: (order.append("wait"), real_wait(*a, **k))[1]

    assert order[:2] == ["flush", "wait"]


def test_unit_file_limits_memory():
    unit = Path(__file__).resolve().parents[2] / "deploy" / "systemd" / "devicehub-api.service"
    text = unit.read_text(encoding="utf-8")
    assert re.search(r"^MemoryMax=\d+M$", text, re.M)
    assert "TimeoutStopSec=20" in text


def test_unit_file_sandboxes_the_server_but_lets_it_write_its_data():
    root = Path(__file__).resolve().parents[2]
    text = (root / "deploy" / "systemd" / "devicehub-api.service").read_text(encoding="utf-8")
    settings = dict(
        line.split("=", 1) for line in text.splitlines() if "=" in line and line[0].isalpha()
    )
    assert settings["ProtectSystem"] == "strict"
    assert settings["ProtectHome"] == "read-only"
    assert settings["UMask"] == "0077"
    writable = settings["ReadWritePaths"].split()
    # The default database, backup and download directories, and the SSH key
    # .env.example suggests, all sit in server/data.
    app_dir = settings["WorkingDirectory"]
    assert f"{app_dir}/server/data" in writable
    example = (root / ".env.example").read_text(encoding="utf-8")
    key = re.search(r"^# DEVICEHUB_SSH_KEY_PATH=(\S+)$", example, re.M)
    assert key and key.group(1).startswith(f"{app_dir}/server/data/")
    # The NAS copy directory is optional: "-" lets the unit start without it.
    assert all(p.startswith(("/", "-/")) for p in writable)


def test_agent_token_name_fits_its_column(client, admin):
    from sqlalchemy import select

    from app.core.auth import new_agent_token
    from app.models import ApiToken, Device

    device_id = admin.add_device("N" * 64)
    admin.issue_token(device_id)
    with client.app.state.session_factory() as session:
        names = session.scalars(select(ApiToken.name)).all()
        assert names and all(len(n) <= 64 for n in names)
        row, _ = new_agent_token(session.get(Device, device_id))
    assert row.name == ("agent:" + "N" * 64)[:64]
