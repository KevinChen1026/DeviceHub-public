from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy import select

from app import cli
from app.config import Settings
from app.database import make_engine, make_session_factory
from app.models import AuditLog, Device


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
    args = ("add-device", "DESKTOP", "--type", "desktop", "--location", "home")
    assert run_cli(tmp_path, monkeypatch, *args) == 0
    assert "no reachability probe" in capsys.readouterr().out

    args = ("set-device", "DESKTOP", "--lan-ip", "192.168.1.20", "--probe-port", "22")
    assert run_cli(tmp_path, monkeypatch, *args) == 0
    assert "probe 192.168.1.20:22" in capsys.readouterr().out

    assert run_cli(tmp_path, monkeypatch, "set-device", "DESKTOP", "--probe-port", "0") == 0
    assert "no reachability probe" in capsys.readouterr().out

    assert run_cli(tmp_path, monkeypatch, "set-device", "MISSING", "--probe-port", "22") == 1


def test_add_device_needs_a_location(tmp_path, monkeypatch, capsys):
    assert run_cli(tmp_path, monkeypatch, "add-device", "PC", "--type", "desktop") == 1
    assert "--location" in capsys.readouterr().err


def _device(tmp_path, name: str) -> Device:
    settings = Settings(_env_file=None, db_path=tmp_path / "cli.db")
    with make_session_factory(make_engine(settings.database_url))() as session:
        return session.scalar(select(Device).where(Device.name == name))


def test_addresses_are_stored_where_given_and_location_picks_the_probe(
    tmp_path, monkeypatch, capsys
):
    # A 100.x LAN or a 192.168.x Tailscale entry is the user's call, not guessed.
    args = (
        "add-device", "DESKTOP", "--type", "desktop", "--location", "home",
        "--lan-ip", "100.70.0.5", "--tailscale", "192.168.0.9", "--probe-port", "22",
    )  # fmt: skip
    assert run_cli(tmp_path, monkeypatch, *args) == 0
    assert "probe 100.70.0.5:22" in capsys.readouterr().out
    device = _device(tmp_path, "DESKTOP")
    assert (device.lan_ip, device.tailscale_address) == ("100.70.0.5", "192.168.0.9")

    assert run_cli(tmp_path, monkeypatch, "set-device", "DESKTOP", "--location", "remote") == 0
    assert "probe 192.168.0.9:22" in capsys.readouterr().out
    assert _device(tmp_path, "DESKTOP").network_location == "remote"


def test_cli_changes_are_recorded_in_the_audit_trail(tmp_path, monkeypatch, capsys):
    run_cli(tmp_path, monkeypatch, "add-device", "PC", "--type", "desktop", "--location", "home")
    run_cli(tmp_path, monkeypatch, "set-device", "PC", "--lan-ip", "192.168.0.5")
    run_cli(tmp_path, monkeypatch, "issue-token", "PC")
    prefix = capsys.readouterr().out.strip().splitlines()[-1][:10]
    run_cli(tmp_path, monkeypatch, "revoke-token", prefix)

    settings = Settings(_env_file=None, db_path=tmp_path / "cli.db")
    with make_session_factory(make_engine(settings.database_url))() as session:
        rows = session.scalars(select(AuditLog).order_by(AuditLog.id)).all()
    assert [(r.actor, r.action, r.subject) for r in rows] == [
        ("cli", "device_added", "PC"),
        ("cli", "device_updated", "PC"),
        ("cli", "token_issued", "PC"),
        ("cli", "token_revoked", "PC"),
    ]
