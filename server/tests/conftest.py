from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.auth import TOKEN_PREFIX_LENGTH, generate_token, hash_token
from app.main import create_app
from app.models import TOKEN_TYPE_AGENT, ApiToken, Device
from devicehub_shared import PROTOCOL_VERSION

DEV_USER = "dev@example.com"


def make_settings(tmp_path, **overrides) -> Settings:
    values = {
        "db_path": tmp_path / "test.db",
        "dev_user": DEV_USER,
        # Long enough that the background flush never fires during a test.
        "flush_interval_s": 3600,
        # The monitor runs once at startup (no devices yet); tests then drive
        # run_checks() themselves.
        "probe_interval_s": 3600,
        # Same for rollups: tests call Maintenance.run() with their own clock.
        "rollup_interval_s": 3600,
        # Not even once at startup: that run uses the real clock and could delete
        # rows a test has just added for its own clock.
        "rollup_on_start": False,
        # And for the server's own metrics: tests call SelfMonitor.tick().
        "self_interval_s": 3600,
        # No scheduled backup at startup: tests call BackupService themselves.
        "backup_time": "off",
    }
    values.update(overrides)
    # _env_file=None: tests must not pick up the developer's real .env.
    return Settings(_env_file=None, **values)


@pytest.fixture(autouse=True)
def _no_real_env_file(monkeypatch):
    """Nor do code paths that build Settings() themselves (devicehub-admin,
    the server's run()): tests set what they need with environment variables."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as test_client:
        yield test_client


class Admin:
    """Creates devices and tokens directly in the test database."""

    def __init__(self, client: TestClient) -> None:
        self._session_factory = client.app.state.session_factory

    def add_device(
        self, name: str, device_type: str = "laptop", enabled: bool = True, **fields
    ) -> int:
        with self._session_factory.begin() as session:
            device = Device(name=name, device_type=device_type, enabled=enabled, **fields)
            session.add(device)
            session.flush()
            return device.id

    def issue_token(self, device_id: int | None, token_type: str = TOKEN_TYPE_AGENT, **fields):
        token = generate_token()
        with self._session_factory.begin() as session:
            session.add(
                ApiToken(
                    token_type=token_type,
                    device_id=device_id,
                    name="test",
                    token_hash=hash_token(token),
                    token_prefix=token[:TOKEN_PREFIX_LENGTH],
                    **fields,
                )
            )
        return token


@pytest.fixture
def admin(client) -> Admin:
    return Admin(client)


def heartbeat_body(**overrides) -> dict:
    body = {
        "protocol_version": PROTOCOL_VERSION,
        "agent_version": "0.1.0",
        "hostname": "TEST-HOST",
        "os_name": "Windows",
        "os_version": "11",
        "collected_at": datetime.now(UTC).isoformat(),
        "metrics": {
            "cpu_percent": 12.5,
            "ram_used_bytes": 4 * 1024**3,
            "ram_total_bytes": 16 * 1024**3,
        },
    }
    body.update(overrides)
    return body


def full_settings(body: dict) -> dict:
    """A PUT /api/settings/devices/{id} body: `body` plus every field it leaves
    out, at the default a POST would give it. PUT requires every field."""
    from app.schemas.settings import DeviceSettingsIn

    defaults = {
        name: info.get_default()
        for name, info in DeviceSettingsIn.model_fields.items()
        if not info.is_required()
    }
    return {**defaults, **body}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def power_client(tmp_path):
    """A server whose power service has a fake LAN and a fake ssh, and a key file."""
    from power_fakes import FakeSsh, Network

    key = tmp_path / "id_power"
    key.write_text("not a real key")
    settings = make_settings(
        tmp_path,
        ssh_key_path=key,
        sleep_timeout_s=30,
        power_probe_interval_s=0.01,
        wol_timeout_s=30,
        wol_probe_interval_s=0.01,
    )
    with TestClient(create_app(settings)) as client:
        network = Network()
        power = client.app.state.power
        power.probe = network.probe
        power.ssh = FakeSsh(network)
        client.app.state.wake.probe = network.probe
        client.app.state.wake.send = lambda mac, broadcast: None
        client.app.state.wake.packet_gap_s = 0
        client.network = network
        client.ssh = power.ssh
        yield client
