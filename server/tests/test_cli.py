from datetime import UTC, datetime, timedelta, timezone

from app import cli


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
