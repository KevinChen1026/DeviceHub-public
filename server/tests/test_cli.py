from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import cli
from app.config import Settings
from app.database import make_engine, make_session_factory
from app.models import Device


def test_times_are_shown_in_the_local_timezone(monkeypatch):
    taipei = timezone(timedelta(hours=8))
    stored = datetime(2026, 11, 13, 14, 9, 57, tzinfo=UTC)

    class FakeDatetime(datetime):
        def astimezone(self, tz=None):
            return datetime.astimezone(self, tz or taipei)

    local = cli._local_time(FakeDatetime.fromtimestamp(stored.timestamp(), tz=UTC))

    assert local == "2026-11-13 22:09:57 +0800"


def run_cli(tmp_path, monkeypatch, *argv) -> int:
    monkeypatch.setenv("DEVICEHUB_DB_PATH", str(tmp_path / "cli.db"))
    return cli.main(list(argv))


def test_set_device_configures_and_clears_the_probe(tmp_path, monkeypatch, capsys):
    assert run_cli(tmp_path, monkeypatch, "add-device", "DESKTOP", "--type", "desktop") == 0
    assert "no reachability probe" in capsys.readouterr().out

    args = ("set-device", "DESKTOP", "--address", "192.168.1.20", "--probe-port", "22")
    assert run_cli(tmp_path, monkeypatch, *args) == 0
    assert "probe 192.168.1.20:22" in capsys.readouterr().out

    assert run_cli(tmp_path, monkeypatch, "set-device", "DESKTOP", "--probe-port", "0") == 0
    assert "no reachability probe" in capsys.readouterr().out

    assert run_cli(tmp_path, monkeypatch, "set-device", "MISSING", "--probe-port", "22") == 1


@pytest.mark.parametrize(
    ("address", "field"),
    [
        ("192.168.0.123", "lan_ip"),
        ("10.0.0.5", "lan_ip"),
        ("100.101.102.103", "tailscale_address"),
        ("desktop.tail1234.ts.net", "tailscale_address"),
        ("desktop", "tailscale_address"),
        ("fd7a:115c:a1e0::1", "tailscale_address"),
    ],
)
def test_set_device_stores_the_address_by_kind(tmp_path, monkeypatch, capsys, address, field):
    run_cli(tmp_path, monkeypatch, "add-device", "DESKTOP", "--type", "desktop")
    args = ("set-device", "DESKTOP", "--address", address, "--probe-port", "22")
    assert run_cli(tmp_path, monkeypatch, *args) == 0
    kind = "LAN" if field == "lan_ip" else "Tailscale"
    assert f"probe {address}:22 ({kind})" in capsys.readouterr().out

    settings = Settings(_env_file=None, db_path=tmp_path / "cli.db")
    with make_session_factory(make_engine(settings.database_url))() as session:
        device = session.scalar(select(Device).where(Device.name == "DESKTOP"))
    other = "tailscale_address" if field == "lan_ip" else "lan_ip"
    assert (getattr(device, field), getattr(device, other)) == (address, None)
