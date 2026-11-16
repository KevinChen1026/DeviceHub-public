import time
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import cli
from app.config import Settings
from app.database import make_engine, make_session_factory
from app.models import ApiToken, AuditLog, Device


def test_times_are_converted_by_the_real_local_timezone_rules():
    """No fake: the expected text comes from an independent conversion.

    Whatever zone the machine is in (UTC on CI), the shown time must be the stored
    instant, with the offset of that zone on that date, in the documented format.
    """
    for stored in (
        datetime(2026, 1, 13, 14, 9, 57, tzinfo=UTC),
        datetime(2026, 7, 13, 14, 9, 57, tzinfo=UTC),  # the other side of any DST
    ):
        shown = cli._local_time(stored)
        parsed = datetime.strptime(shown, "%Y-%m-%d %H:%M:%S %z")
        assert parsed == stored  # the same instant, not just the same digits
        assert parsed.utcoffset() == stored.astimezone().utcoffset()
        assert shown == stored.astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="TZ cannot be changed at runtime on Windows")
@pytest.mark.parametrize(
    ("zone", "when", "expected"),
    [
        ("Asia/Taipei", datetime(2026, 11, 13, 14, 9, 57, tzinfo=UTC), "2026-11-13 22:09:57 +0800"),
        ("UTC", datetime(2026, 11, 13, 14, 9, 57, tzinfo=UTC), "2026-11-13 14:09:57 +0000"),
        # Daylight saving: the offset depends on the date.
        (
            "America/New_York",
            datetime(2026, 1, 13, 14, 9, 57, tzinfo=UTC),
            "2026-01-13 09:09:57 -0500",
        ),
        (
            "America/New_York",
            datetime(2026, 7, 13, 14, 9, 57, tzinfo=UTC),
            "2026-07-13 10:09:57 -0400",
        ),
    ],
)
def test_times_are_shown_in_a_fixed_local_timezone(monkeypatch, zone, when, expected):
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        assert cli._local_time(when) == expected
    finally:
        monkeypatch.undo()
        time.tzset()


def run_cli(tmp_path, monkeypatch, *argv) -> int:
    monkeypatch.setenv("DEVICEHUB_DB_PATH", str(tmp_path / "cli.db"))
    return cli.main(list(argv))


def test_set_device_configures_and_clears_the_probe(tmp_path, monkeypatch, capsys):
    args = ("add-device", "DESKTOP", "--type", "desktop", "--location", "home")
    assert run_cli(tmp_path, monkeypatch, *args, "--lan-ip", "192.168.1.20") == 0
    assert "no reachability probe" in capsys.readouterr().out

    args = ("set-device", "DESKTOP", "--lan-ip", "192.168.1.21", "--probe-port", "22")
    assert run_cli(tmp_path, monkeypatch, *args) == 0
    assert "probe 192.168.1.21:22" in capsys.readouterr().out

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
    run_cli(
        tmp_path, monkeypatch,
        "add-device", "PC", "--type", "desktop", "--location", "home", "--lan-ip", "192.168.0.4",
    )  # fmt: skip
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


def _add(tmp_path, monkeypatch, name, *extra) -> int:
    return run_cli(tmp_path, monkeypatch, "add-device", name, "--type", "desktop", *extra)


def _count(tmp_path, model) -> int:
    settings = Settings(_env_file=None, db_path=tmp_path / "cli.db")
    with make_session_factory(make_engine(settings.database_url))() as session:
        return len(session.scalars(select(model)).all())


def test_add_device_strips_the_name(tmp_path, monkeypatch):
    assert _add(tmp_path, monkeypatch, "  PC \n", "--location", "home", "--lan-ip", "10.0.0.2") == 0
    assert _device(tmp_path, "PC") is not None
    # The stripped name is the one checked for duplicates.
    assert _add(tmp_path, monkeypatch, " PC", "--location", "home", "--lan-ip", "10.0.0.3") == 1
    assert _count(tmp_path, Device) == 1


def test_add_device_validates_like_the_api(tmp_path, monkeypatch, capsys):
    # A home device needs lan_ip.
    assert _add(tmp_path, monkeypatch, "PC", "--location", "home") == 1
    assert "區網 IP" in capsys.readouterr().err
    # A malformed IP.
    args = ("--location", "home", "--lan-ip", "999.1.1.1")
    assert _add(tmp_path, monkeypatch, "PC", *args) == 1
    err = capsys.readouterr().err
    assert "lan_ip" in err and "Traceback" not in err
    # A remote device needs a Tailscale address.
    assert _add(tmp_path, monkeypatch, "PC", "--location", "remote") == 1
    assert "Tailscale" in capsys.readouterr().err
    assert _count(tmp_path, Device) == 0
    assert _count(tmp_path, AuditLog) == 0


def test_set_device_validates_the_merged_result_and_changes_nothing(tmp_path, monkeypatch, capsys):
    assert _add(tmp_path, monkeypatch, "PC", "--location", "remote", "--tailscale", "pc") == 0
    # Moving it home without a LAN IP leaves a home device with no lan_ip.
    assert run_cli(tmp_path, monkeypatch, "set-device", "PC", "--location", "home") == 1
    assert "區網 IP" in capsys.readouterr().err
    assert run_cli(tmp_path, monkeypatch, "set-device", "PC", "--tailscale", "") == 1
    assert run_cli(tmp_path, monkeypatch, "set-device", "PC", "--tailscale", "bad host") == 1
    device = _device(tmp_path, "PC")
    assert (device.network_location, device.tailscale_address) == ("remote", "pc")
    assert _count(tmp_path, AuditLog) == 1  # only the add

    args = ("set-device", "PC", "--location", "home", "--lan-ip", "10.0.0.9")
    assert run_cli(tmp_path, monkeypatch, *args) == 0
    assert _device(tmp_path, "PC").lan_ip == "10.0.0.9"


def test_set_device_cannot_empty_the_home_lan_ip(tmp_path, monkeypatch):
    assert _add(tmp_path, monkeypatch, "PC", "--location", "home", "--lan-ip", "10.0.0.2") == 0
    assert run_cli(tmp_path, monkeypatch, "set-device", "PC", "--lan-ip", "") == 1
    assert _device(tmp_path, "PC").lan_ip == "10.0.0.2"


def test_no_token_for_a_nas_or_the_server_device(tmp_path, monkeypatch, capsys):
    args = ("add-device", "NAS", "--type", "nas", "--location", "home", "--lan-ip", "10.0.0.5")
    assert run_cli(tmp_path, monkeypatch, *args) == 0
    capsys.readouterr()
    assert run_cli(tmp_path, monkeypatch, "issue-token", "NAS") == 1
    assert "no agent token" in capsys.readouterr().err

    settings = Settings(_env_file=None, db_path=tmp_path / "cli.db")
    with make_session_factory(make_engine(settings.database_url))() as session:
        _add(tmp_path, monkeypatch, "PI", "--location", "home", "--lan-ip", "10.0.0.6")
        session.scalar(select(Device).where(Device.name == "PI")).is_server = True
        session.commit()
    assert run_cli(tmp_path, monkeypatch, "issue-token", "PI") == 1
    assert _count(tmp_path, ApiToken) == 0


def _two_tokens(tmp_path, monkeypatch, capsys) -> list[str]:
    _add(tmp_path, monkeypatch, "A", "--location", "home", "--lan-ip", "10.0.0.2")
    run_cli(tmp_path, monkeypatch, "issue-token", "A")
    first = capsys.readouterr().out.strip().splitlines()[-1]
    run_cli(tmp_path, monkeypatch, "issue-token", "A")
    second = capsys.readouterr().out.strip().splitlines()[-1]
    return [first, second]


def test_revoke_token_refuses_an_empty_or_short_prefix(tmp_path, monkeypatch, capsys):
    _add(tmp_path, monkeypatch, "A", "--location", "home", "--lan-ip", "10.0.0.2")
    run_cli(tmp_path, monkeypatch, "issue-token", "A")
    capsys.readouterr()
    for prefix in ("", "...", "dh_", "dh_A"):
        assert run_cli(tmp_path, monkeypatch, "revoke-token", prefix) == 1
    settings = Settings(_env_file=None, db_path=tmp_path / "cli.db")
    with make_session_factory(make_engine(settings.database_url))() as session:
        assert session.scalar(select(ApiToken)).revoked_at is None


def test_revoke_token_accepts_a_pasted_prefix_with_dots(tmp_path, monkeypatch, capsys):
    _add(tmp_path, monkeypatch, "A", "--location", "home", "--lan-ip", "10.0.0.2")
    run_cli(tmp_path, monkeypatch, "issue-token", "A")
    token = capsys.readouterr().out.strip().splitlines()[-1]
    run_cli(tmp_path, monkeypatch, "list")
    listed = [ln for ln in capsys.readouterr().out.splitlines() if "..." in ln][0].split()[0]
    assert listed.endswith("...")
    assert run_cli(tmp_path, monkeypatch, "revoke-token", listed) == 0
    settings = Settings(_env_file=None, db_path=tmp_path / "cli.db")
    with make_session_factory(make_engine(settings.database_url))() as session:
        assert session.scalar(select(ApiToken)).revoked_at is not None
    assert token.startswith(listed.removesuffix("..."))


def test_revoke_token_lists_an_ambiguous_prefix_and_revokes_nothing(tmp_path, monkeypatch, capsys):
    _two_tokens(tmp_path, monkeypatch, capsys)
    assert run_cli(tmp_path, monkeypatch, "revoke-token", "dh_") == 1  # too short
    capsys.readouterr()
    # Both tokens share "dh_" + some characters only by chance, so force the match.
    settings = Settings(_env_file=None, db_path=tmp_path / "cli.db")
    with make_session_factory(make_engine(settings.database_url))() as session:
        for token in session.scalars(select(ApiToken)):
            token.token_prefix = "dh_SAMEPRE"
        session.commit()
    assert run_cli(tmp_path, monkeypatch, "revoke-token", "dh_SAME") == 1
    err = capsys.readouterr().err
    assert err.count("dh_SAMEPRE...") == 2
    with make_session_factory(make_engine(settings.database_url))() as session:
        assert all(t.revoked_at is None for t in session.scalars(select(ApiToken)))
