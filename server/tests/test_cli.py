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
