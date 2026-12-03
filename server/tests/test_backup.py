"""Daily database backups: snapshots, pruning, the second copy, scheduling,
the 設定 page's API, and `devicehub-admin restore` (plan 11.5)."""

import os
import socket
import sqlite3
import stat
import sys
import threading
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from app import cli
from app.config import SERVER_DIR, Settings
from app.core import backup as backup_module
from app.core.backup import BackupService, list_backups, snapshot
from app.core.rollup import apply_retention
from app.main import create_app
from app.models import (
    AUDIT_BACKUP_REQUESTED,
    BACKUP_FAILED,
    BACKUP_MANUAL,
    BACKUP_SCHEDULED,
    BACKUP_SCHEDULER,
    BACKUP_SUCCEEDED,
    COPY_FAILED,
    COPY_SKIPPED,
    COPY_SUCCEEDED,
    AuditLog,
    Backup,
)
from app.models.backup import COPY_RUNNING
from conftest import DEV_USER, make_settings

TZ = ZoneInfo("Asia/Taipei")
URL = "/api/settings/backups"
WRITE = {"X-DeviceHub-Request": "1"}


def local(*args) -> datetime:
    return datetime(*args, tzinfo=TZ).astimezone(UTC)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def make_service(client, clock, is_mount=lambda _path: False, **overrides) -> BackupService:
    state = client.app.state
    settings = state.settings.model_copy(update={"backup_time": "03:30", **overrides})
    return BackupService(settings, state.session_factory, clock=clock, is_mount=is_mount)


def backup_dir(client):
    return client.app.state.settings.backup_path


def names(directory) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def rows(client) -> list[Backup]:
    with client.app.state.session_factory() as session:
        return list(session.scalars(select(Backup).order_by(Backup.id)))


def device_names(db_file) -> list[str]:
    with closing(sqlite3.connect(db_file)) as conn:
        return [name for (name,) in conn.execute("SELECT name FROM devices ORDER BY name")]


# ---------- snapshot ----------


def test_backup_is_a_checked_copy_of_the_live_database(client, admin):
    admin.add_device("DESKTOP", "desktop")
    service = make_service(client, Clock(local(2026, 11, 14, 3, 30)))

    row, started = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)

    assert started
    assert (row.status, row.copy_status, row.error_message) == (
        BACKUP_SUCCEEDED,
        COPY_SKIPPED,
        None,
    )
    # Named after the local time, with nothing else left in the directory.
    assert names(backup_dir(client)) == ["devicehub-20261114-0330.db"]
    file = backup_dir(client) / row.file_name
    assert row.size_bytes == file.stat().st_size > 0
    assert backup_module.integrity_problem(file) is None
    assert device_names(file) == ["DESKTOP"]
    # One self-contained file: not in WAL mode, so nothing is left beside it.
    with closing(sqlite3.connect(file)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert [r.file_name for r in rows(client)] == [row.file_name]


def test_two_backups_in_the_same_minute_do_not_collide(client):
    service = make_service(client, Clock(local(2026, 11, 14, 3, 30)))

    first, _ = service.run(BACKUP_MANUAL, DEV_USER)
    second, _ = service.run(BACKUP_MANUAL, DEV_USER)

    assert first.file_name == "devicehub-20261114-0330.db"
    assert second.file_name == "devicehub-20261114-0330-2.db"
    # Newest first, by name rather than by file time.
    assert [p.name for p in list_backups(backup_dir(client))] == [
        second.file_name,
        first.file_name,
    ]


def test_backup_that_fails_the_integrity_check_is_discarded(client, monkeypatch):
    monkeypatch.setattr(
        backup_module, "integrity_problem", lambda _path: "row 3 missing from index"
    )
    service = make_service(client, Clock(local(2026, 11, 14, 3, 30)))

    row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)

    assert row.status == BACKUP_FAILED
    assert row.file_name is None and row.size_bytes is None
    assert "row 3 missing from index" in row.error_message
    assert names(backup_dir(client)) == []


def test_missing_database_is_a_recorded_failure(client, tmp_path):
    service = make_service(
        client, Clock(local(2026, 11, 14, 3, 30)), db_path=tmp_path / "nowhere.db"
    )

    row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)

    assert row.status == BACKUP_FAILED
    assert "nowhere.db" in row.error_message
    assert not (tmp_path / "nowhere.db").exists()


def test_integrity_check_rejects_a_file_that_is_not_a_database(tmp_path):
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"this is not a database" * 100)

    assert backup_module.integrity_problem(junk) is not None


# ---------- pruning ----------


def test_only_the_newest_backups_are_kept(client):
    clock = Clock(local(2026, 11, 10, 3, 30))
    service = make_service(client, clock, backup_keep=2)
    directory = backup_dir(client)
    directory.mkdir()
    # Not ours to delete: only files named like a backup are pruned.
    (directory / "notes.txt").write_text("keep me")
    (directory / "devicehub-manual-copy.db").write_bytes(b"")

    for _ in range(4):
        service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)
        clock.now += timedelta(days=1)

    assert names(directory) == [
        "devicehub-20261112-0330.db",
        "devicehub-20261113-0330.db",
        "devicehub-manual-copy.db",
        "notes.txt",
    ]


def test_backup_written_with_a_clock_that_went_back_is_kept(client):
    clock = Clock(local(2026, 11, 14, 3, 30))
    service = make_service(client, clock, backup_keep=2)
    for _ in range(2):
        service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)
        clock.now += timedelta(days=1)

    # The clock is a year behind (no RTC, no NTP yet): the new name sorts oldest.
    clock.now = local(2025, 11, 14, 3, 30)
    row, _ = service.run(BACKUP_MANUAL, DEV_USER)

    assert row.status == BACKUP_SUCCEEDED
    assert (backup_dir(client) / row.file_name).is_file()
    # It takes one of the two places; the newest of the others keeps the other.
    assert names(backup_dir(client)) == [
        "devicehub-20251114-0330.db",
        "devicehub-20261115-0330.db",
    ]


def test_prune_keeps_the_protected_file_even_with_keep_one(tmp_path):
    for name in ("devicehub-20261114-0330.db", "devicehub-20261115-0330.db"):
        (tmp_path / name).write_bytes(b"")
    new = tmp_path / "devicehub-20200101-0000.db"
    new.write_bytes(b"")

    assert backup_module.prune(tmp_path, 1, protect=new) == 2
    assert names(tmp_path) == [new.name]


def test_snapshot_is_synced_before_its_rename(client, monkeypatch):
    synced = []
    real = backup_module.copy_database

    def copy_database(source, target):
        real(source, target)
        synced.append(target.name)

    monkeypatch.setattr(backup_module, "copy_database", copy_database)
    row, _ = make_service(client, Clock(local(2026, 11, 14, 3, 30))).run(
        BACKUP_SCHEDULED, BACKUP_SCHEDULER
    )
    # database.copy_database fsyncs the file it wrote before returning.
    assert synced == [backup_module.TMP_NAME]
    assert row.status == BACKUP_SUCCEEDED


# ---------- second copy ----------


def _hung_share(tmp_path):
    """A copy directory whose mount check blocks until `release` is set."""
    nas = tmp_path / "nas"
    nas.mkdir()
    release = threading.Event()

    def is_mount(_path: str) -> bool:
        release.wait(30)
        return True

    return nas, release, is_mount


def test_hung_copy_is_recorded_as_failed_and_does_not_block(client, tmp_path):
    nas, release, is_mount = _hung_share(tmp_path)
    clock = Clock(local(2026, 11, 14, 3, 30))
    service = make_service(
        client, clock, is_mount=is_mount, backup_copy_dir=nas, backup_copy_timeout_s=0.3
    )
    try:
        started = time.monotonic()
        row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)
        assert time.monotonic() - started < 5

        assert (row.status, row.copy_status) == (BACKUP_SUCCEEDED, COPY_FAILED)
        assert "0.3 秒" in row.error_message
        (saved,) = rows(client)
        assert (saved.status, saved.copy_status, saved.file_name) == (
            BACKUP_SUCCEEDED,
            COPY_FAILED,
            row.file_name,
        )
        assert not service.running

        # The next day: the local backup still happens; no second copy piles up.
        clock.now += timedelta(days=1)
        second, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)
        assert (second.status, second.copy_status) == (BACKUP_SUCCEEDED, COPY_FAILED)
        assert "上一次" in second.error_message
        assert names(nas) == []
    finally:
        release.set()

    # The stuck copy ends after all: its real outcome replaces the timeout note.
    service._copy_job.done.wait(10)
    first = rows(client)[0]
    assert (first.copy_status, first.error_message) == (COPY_SUCCEEDED, None)
    assert names(nas) == [first.file_name]


def test_shutdown_stops_waiting_for_a_copy(client, tmp_path):
    nas, release, is_mount = _hung_share(tmp_path)
    service = make_service(
        client,
        Clock(local(2026, 11, 14, 3, 30)),
        is_mount=is_mount,
        backup_copy_dir=nas,
        backup_copy_timeout_s=60,
    )
    got = []
    runner = threading.Thread(target=lambda: got.append(service.run(BACKUP_MANUAL, DEV_USER)))
    try:
        runner.start()
        deadline = time.monotonic() + 10
        while service._copy_job is None and time.monotonic() < deadline:
            time.sleep(0.01)
        service.begin_shutdown()
        assert service.wait(timeout=5)
        runner.join(5)
        ((row, _),) = got
        assert (row.status, row.copy_status) == (BACKUP_SUCCEEDED, COPY_FAILED)
        assert "停止" in rows(client)[0].error_message
    finally:
        release.set()
    # After shutdown the late copy no longer writes to the database.
    service._copy_job.done.wait(10)
    assert "停止" in rows(client)[0].error_message


def test_wait_gives_up_after_its_timeout(client):
    service = make_service(client, Clock(local(2026, 11, 14, 3, 30)))
    service._lock.acquire()
    try:
        assert service.wait(timeout=0.05) is False
    finally:
        service._lock.release()
    assert service.wait(timeout=0.05) is True


def test_copy_is_refused_when_the_directory_is_not_a_mount_point(client, tmp_path):
    nas = tmp_path / "nas"
    nas.mkdir()
    service = make_service(
        client, Clock(local(2026, 11, 14, 3, 30)), is_mount=lambda _path: False, backup_copy_dir=nas
    )

    row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)

    # The local backup stands; nothing was written where the NAS should be.
    assert (row.status, row.copy_status) == (BACKUP_SUCCEEDED, COPY_FAILED)
    assert "掛載" in row.error_message
    assert names(nas) == []
    assert names(backup_dir(client)) == [row.file_name]


def test_copy_goes_to_the_mounted_directory_and_is_pruned_there(client, tmp_path):
    nas = tmp_path / "nas"
    nas.mkdir()
    (nas / "family-photos.zip").write_bytes(b"")
    asked = []

    def is_mount(path: str) -> bool:
        asked.append(path)
        return True

    clock = Clock(local(2026, 11, 12, 3, 30))
    service = make_service(client, clock, is_mount=is_mount, backup_copy_dir=nas, backup_keep=2)

    for _ in range(3):
        row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)
        clock.now += timedelta(days=1)

    assert (row.status, row.copy_status, row.error_message) == (
        BACKUP_SUCCEEDED,
        COPY_SUCCEEDED,
        None,
    )
    assert asked[0] == str(nas)
    assert names(nas) == [
        "devicehub-20261113-0330.db",
        "devicehub-20261114-0330.db",
        "family-photos.zip",
    ]
    local_file = backup_dir(client) / row.file_name
    assert (nas / row.file_name).read_bytes() == local_file.read_bytes()


def test_copy_error_does_not_fail_the_local_backup(client, tmp_path):
    # "Mounted" but not there: what an unreachable share looks like to the copy.
    service = make_service(
        client,
        Clock(local(2026, 11, 14, 3, 30)),
        is_mount=lambda _path: True,
        backup_copy_dir=tmp_path / "gone",
    )

    row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)

    assert (row.status, row.copy_status) == (BACKUP_SUCCEEDED, COPY_FAILED)
    assert row.error_message.startswith("複本：")
    assert names(backup_dir(client)) == [row.file_name]


# ---------- scheduling ----------


def test_daily_backup_runs_once_after_the_scheduled_time(client):
    clock = Clock(local(2026, 11, 14, 3, 29))
    service = make_service(client, clock)
    assert service.run_if_due() is None

    clock.now = local(2026, 11, 14, 3, 30)
    row = service.run_if_due()
    assert (row.trigger, row.requested_by, row.status) == (
        BACKUP_SCHEDULED,
        BACKUP_SCHEDULER,
        BACKUP_SUCCEEDED,
    )

    clock.now = local(2026, 11, 14, 23, 59)
    assert service.run_if_due() is None
    clock.now = local(2026, 11, 15, 3, 29)
    assert service.run_if_due() is None
    clock.now = local(2026, 11, 15, 3, 31)
    assert service.run_if_due() is not None
    assert len(rows(client)) == 2


def test_missed_backup_is_caught_up_after_a_restart(client):
    clock = Clock(local(2026, 11, 13, 3, 30))
    make_service(client, clock).run_if_due()

    # The server was off at 03:30 on the 14th and comes back at 10:00.
    clock.now = local(2026, 11, 14, 10, 0)
    restarted = make_service(client, clock)
    assert restarted.due()
    assert restarted.run_if_due().file_name == "devicehub-20261114-1000.db"

    # Restarted again the same day: today's backup is already there.
    assert not make_service(client, clock).due()


def test_manual_backup_today_counts_as_todays_backup(client):
    clock = Clock(local(2026, 11, 14, 1, 0))
    service = make_service(client, clock)
    service.run(BACKUP_MANUAL, DEV_USER)

    clock.now = local(2026, 11, 14, 3, 30)

    assert not service.due()
    assert not make_service(client, clock).due()


def test_failed_scheduled_backup_is_retried_hourly(client, tmp_path):
    clock = Clock(local(2026, 11, 14, 3, 30))
    broken = make_service(client, clock, db_path=tmp_path / "nowhere.db")
    assert broken.run_if_due().status == BACKUP_FAILED

    clock.now = local(2026, 11, 14, 3, 31)
    assert not broken.due()
    clock.now = local(2026, 11, 14, 4, 29)
    assert not broken.due()
    clock.now = local(2026, 11, 14, 4, 30)
    assert broken.due()


class _RecordsFail:
    """A session factory whose write transactions fail (disk full, read-only)
    while `broken` is set; reads still work."""

    def __init__(self, real) -> None:
        self._real = real
        self.broken = True

    def __call__(self, *args, **kwargs):
        return self._real(*args, **kwargs)

    def begin(self, *args, **kwargs):
        if self.broken:
            raise sa.exc.OperationalError("INSERT", {}, Exception("database or disk is full"))
        return self._real.begin(*args, **kwargs)


@pytest.mark.parametrize("snapshot_works", [True, False])
def test_a_backup_whose_record_cannot_be_written_is_not_redone_every_minute(
    client, tmp_path, snapshot_works
):
    # P3-24: due() saw no backup today and ran again on every tick; each run
    # pushed one more older daily backup out.
    clock = Clock(local(2026, 11, 10, 3, 30))
    service = make_service(client, clock, backup_keep=3)
    for _ in range(3):
        service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)
        clock.now += timedelta(days=1)
    older = names(backup_dir(client))
    assert len(older) == 3

    records = _RecordsFail(client.app.state.session_factory)
    overrides = {} if snapshot_works else {"db_path": tmp_path / "nowhere.db"}
    broken = make_service(client, clock, backup_keep=3, **overrides)
    broken._session_factory = records
    with pytest.raises(sa.exc.OperationalError):
        broken.run_if_due()
    for minutes in range(1, 60):
        clock.now = local(2026, 11, 13, 3, 30) + timedelta(minutes=minutes)
        assert not broken.due()

    found = names(backup_dir(client))
    if snapshot_works:
        # Today's file is there, and two of the older ones still are.
        assert len(found) == 3 and "devicehub-20261113-0330.db" in found
        assert older[1:] == [n for n in found if n != "devicehub-20261113-0330.db"]
        # Tomorrow is another day.
        records.broken = False
        clock.now = local(2026, 11, 14, 3, 30)
        assert broken.due()
    else:
        assert found == older
        # Retried hourly, like a recorded failure.
        clock.now = local(2026, 11, 13, 4, 30)
        assert broken.due()


def test_schedule_can_be_switched_off(client):
    service = make_service(client, Clock(local(2026, 11, 14, 12, 0)), backup_time="off")

    assert not service.due()
    assert service.status().schedule_time is None


def test_a_second_request_waits_for_the_running_backup(client):
    service = make_service(client, Clock(local(2026, 11, 14, 3, 30)))
    first, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)
    got = []

    service._lock.acquire()  # a backup is in progress
    try:
        assert service.running
        waiter = threading.Thread(target=lambda: got.append(service.run(BACKUP_MANUAL, DEV_USER)))
        waiter.start()
        waiter.join(timeout=0.3)
        assert waiter.is_alive() and got == []
    finally:
        service._lock.release()
    waiter.join(timeout=5)

    ((row, started),) = got
    assert not started
    assert row.id == first.id
    assert len(rows(client)) == 1


# ---------- stale flag ----------


def test_stale_until_there_is_a_recent_successful_backup(client, tmp_path):
    clock = Clock(local(2026, 11, 14, 3, 30))
    service = make_service(client, clock)
    assert service.status().stale
    assert service.status().latest is None

    service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)
    status = service.status()
    assert not status.stale
    assert status.last_success_at == clock.now
    assert [f.name for f in status.files] == ["devicehub-20261114-0330.db"]

    clock.now += timedelta(hours=26)
    assert not service.status().stale
    clock.now += timedelta(minutes=1)
    assert service.status().stale


def test_stale_when_the_latest_backup_failed(client, tmp_path):
    clock = Clock(local(2026, 11, 14, 3, 30))
    make_service(client, clock).run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)
    clock.now += timedelta(hours=1)
    make_service(client, clock, db_path=tmp_path / "nowhere.db").run(BACKUP_MANUAL, DEV_USER)

    status = make_service(client, clock).status()

    assert status.stale
    assert status.latest.status == BACKUP_FAILED
    assert status.last_success_at == local(2026, 11, 14, 3, 30)


# ---------- API ----------


def test_backup_card_starts_empty(client):
    body = client.get(URL).json()

    assert body == {
        "latest": None,
        "last_success_at": None,
        "stale": True,
        "running": False,
        "files": [],
        "copy_configured": False,
        # The test app has the schedule switched off (conftest).
        "schedule_time": None,
        "keep": 7,
    }


def test_backup_now_makes_a_backup_and_is_audited(client):
    response = client.post(URL, headers=WRITE)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["started"]
    backup = body["backup"]
    assert (backup["trigger"], backup["requested_by"], backup["status"]) == (
        BACKUP_MANUAL,
        DEV_USER,
        BACKUP_SUCCEEDED,
    )
    assert (backup_dir(client) / backup["file_name"]).is_file()

    status = client.get(URL).json()
    assert not status["stale"]
    assert status["latest"]["id"] == backup["id"]
    assert [(f["name"], f["size_bytes"]) for f in status["files"]] == [
        (backup["file_name"], backup["size_bytes"])
    ]

    entry = client.get("/api/settings/audit").json()["entries"][0]
    assert (entry["actor"], entry["action"], entry["detail"]) == (
        DEV_USER,
        AUDIT_BACKUP_REQUESTED,
        backup["file_name"],
    )


def test_failed_manual_backup_is_reported_and_audited(client, monkeypatch):
    monkeypatch.setattr(backup_module, "integrity_problem", lambda _path: "page 7 is never used")

    body = client.post(URL, headers=WRITE).json()

    assert body["backup"]["status"] == BACKUP_FAILED
    assert "page 7 is never used" in body["backup"]["error_message"]
    assert client.get(URL).json()["stale"]
    entry = client.get("/api/settings/audit").json()["entries"][0]
    assert entry["action"] == AUDIT_BACKUP_REQUESTED
    assert entry["detail"].startswith("失敗：")


@pytest.mark.parametrize("headers", [{}, {**WRITE, "Sec-Fetch-Site": "cross-site"}])
def test_backup_now_needs_the_dashboard_header(client, headers):
    assert client.post(URL, headers=headers).status_code == 403

    assert rows(client) == []
    assert client.get(URL).json()["files"] == []
    with client.app.state.session_factory() as session:
        assert session.scalars(select(AuditLog)).all() == []


def test_backups_need_a_user(tmp_path):
    settings = make_settings(tmp_path, dev_user="", allowed_users="owner@example.com")
    with TestClient(create_app(settings)) as prod_client:
        assert prod_client.get(URL).status_code == 401
        assert prod_client.post(URL, headers=WRITE).status_code == 401
        stranger = {"Tailscale-User-Login": "stranger@example.com"}
        assert prod_client.post(URL, headers={**WRITE, **stranger}).status_code == 403


def test_server_catches_up_on_startup(tmp_path):
    # 00:00 has always passed, and a new database has no backup today.
    nas = tmp_path / "nas"
    settings = make_settings(tmp_path, backup_copy_dir=nas, backup_time="00:00")
    with TestClient(create_app(settings)) as test_client:
        deadline = time.monotonic() + 10
        body = test_client.get(URL).json()
        # The record appears as "copying" first; wait for the copy to settle.
        while time.monotonic() < deadline and (
            body["latest"] is None or body["latest"]["copy_status"] == COPY_RUNNING
        ):
            time.sleep(0.05)
            body = test_client.get(URL).json()

    assert body["copy_configured"]
    assert body["schedule_time"] == "00:00"
    latest = body["latest"]
    assert (latest["trigger"], latest["requested_by"], latest["status"]) == (
        BACKUP_SCHEDULED,
        BACKUP_SCHEDULER,
        BACKUP_SUCCEEDED,
    )
    # tmp_path/nas is no mount point (it does not even exist): nothing is written there.
    assert latest["copy_status"] == COPY_FAILED
    assert not nas.exists()
    assert (settings.backup_path / latest["file_name"]).is_file()


# ---------- retention and settings ----------


def test_old_backup_records_are_deleted_after_a_year(client):
    now = local(2026, 11, 14, 12, 0)
    with client.app.state.session_factory.begin() as session:
        for days in (400, 300):
            at = now - timedelta(days=days)
            session.add(
                Backup(
                    started_at=at,
                    finished_at=at,
                    trigger=BACKUP_SCHEDULED,
                    requested_by=BACKUP_SCHEDULER,
                    status=BACKUP_SUCCEEDED,
                    copy_status=COPY_SKIPPED,
                )
            )
        assert apply_retention(session, now, client.app.state.settings) == 1

    assert [r.started_at for r in rows(client)] == [now - timedelta(days=300)]


def test_backup_settings_defaults_and_validation(tmp_path):
    settings = Settings(_env_file=None, db_path=tmp_path / "data" / "devicehub.db")
    assert settings.backup_path == tmp_path / "data" / "backups"
    assert (settings.backup_time, settings.backup_keep, settings.backup_copy_dir) == (
        "03:30",
        7,
        None,
    )
    assert Settings.model_fields["db_path"].default.parent / "backups" == (
        SERVER_DIR / "data" / "backups"
    )

    # An empty value in .env is "not set", not the current directory.
    blank = Settings(_env_file=None, backup_copy_dir="", backup_dir=" ")
    assert blank.backup_copy_dir is None and blank.backup_dir is None
    assert Settings(_env_file=None, backup_dir=tmp_path / "b").backup_path == tmp_path / "b"

    for bad in ("3:30", "24:00", "03:60", "0330", "noon", ""):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, backup_time=bad)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, backup_keep=0)


def test_migration_adds_and_removes_the_backups_table(tmp_path):
    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    config = Config(str(SERVER_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    engine = sa.create_engine(url)

    command.upgrade(config, "0009")
    assert "backups" not in sa.inspect(engine).get_table_names()
    command.upgrade(config, "0010")
    columns = {c["name"] for c in sa.inspect(engine).get_columns("backups")}
    assert columns == {
        "id",
        "started_at",
        "finished_at",
        "trigger",
        "requested_by",
        "status",
        "file_name",
        "size_bytes",
        "copy_status",
        "error_message",
    }
    command.downgrade(config, "0009")
    assert "backups" not in sa.inspect(engine).get_table_names()
    engine.dispose()


# ---------- one server per database ----------


def test_second_server_on_the_same_database_is_refused(client, tmp_path):
    with (
        pytest.raises(RuntimeError, match="in use"),
        TestClient(create_app(make_settings(tmp_path))),
    ):
        pass


# ---------- devicehub-admin restore ----------


@pytest.fixture
def cli_db(tmp_path, monkeypatch):
    """A database made by the CLI, with nothing listening on its server port.

    The port is bound but never listened on, and held until the test ends: no
    other process can take it, and connecting to it is still refused. (Binding
    and releasing would leave a gap in which another process could listen there.)
    """
    db_file = tmp_path / "data" / "devicehub.db"
    monkeypatch.setenv("DEVICEHUB_DB_PATH", str(db_file))
    monkeypatch.setenv("DEVICEHUB_HOST", "127.0.0.1")
    reserved = socket.socket()
    reserved.bind(("127.0.0.1", 0))
    monkeypatch.setenv("DEVICEHUB_PORT", str(reserved.getsockname()[1]))
    add = (
        "add-device",
        "DESKTOP",
        "--type",
        "desktop",
        "--location",
        "home",
        "--lan-ip",
        "192.168.0.10",
    )
    try:
        assert cli.main(list(add)) == 0
        yield db_file
    finally:
        reserved.close()


def take_backup(db_file) -> str:
    stamp = datetime(2026, 11, 14, 3, 30)
    return str(snapshot(db_file, db_file.parent / "backups", stamp))


def test_restore_swaps_in_the_backup_and_keeps_the_old_database(cli_db, capsys):
    backup_file = take_backup(cli_db)
    add = (
        "add-device",
        "LAPTOP",
        "--type",
        "laptop",
        "--location",
        "home",
        "--lan-ip",
        "192.168.0.11",
    )
    assert cli.main(list(add)) == 0
    assert device_names(cli_db) == ["DESKTOP", "LAPTOP"]
    # What a server that was killed leaves beside the database.
    cli_db.with_name("devicehub.db-wal").write_bytes(b"")
    cli_db.with_name("devicehub.db-shm").write_bytes(b"")
    capsys.readouterr()

    assert cli.main(["restore", backup_file]) == 0

    out = capsys.readouterr().out
    assert "integrity ok" in out and "before-restore" in out
    assert device_names(cli_db) == ["DESKTOP"]
    # One self-contained file: nothing it needs is in a -wal beside it.
    kept = sorted(p.name for p in cli_db.parent.glob("devicehub.db.before-restore-*"))
    assert len(kept) == 1
    # None of the old -wal / -shm is left to mix with the restored database.
    assert not cli_db.with_name("devicehub.db-wal").exists()
    assert not cli_db.with_name("devicehub.db-shm").exists()
    assert device_names(cli_db.parent / kept[0]) == ["DESKTOP", "LAPTOP"]
    # The backup itself is still there, and the restored database works.
    assert device_names(backup_file) == ["DESKTOP"]
    assert cli.main(["list"]) == 0
    assert "DESKTOP" in capsys.readouterr().out


def test_restore_onto_a_machine_without_a_database(cli_db, capsys):
    backup_file = take_backup(cli_db)
    cli_db.unlink()

    assert cli.main(["restore", backup_file]) == 0

    assert "no previous database" in capsys.readouterr().out
    assert device_names(cli_db) == ["DESKTOP"]


def test_restore_upgrades_an_older_backup_on_next_start(cli_db, tmp_path):
    old = tmp_path / "devicehub-20261101-0330.db"
    config = Config(str(SERVER_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{old.as_posix()}")
    command.upgrade(config, "0008")

    assert cli.main(["restore", str(old)]) == 0
    # The admin commands do not upgrade on their own (the server does on start).
    assert cli.main(["list"]) == 1
    assert cli.main(["migrate"]) == 0
    assert cli.main(["list"]) == 0

    with closing(sqlite3.connect(cli_db)) as conn:
        assert conn.execute("SELECT count(*) FROM backups").fetchone() == (0,)


def test_restore_is_refused_while_the_server_runs(cli_db, capsys):
    backup_file = take_backup(cli_db)
    settings = Settings(_env_file=None, dev_user=DEV_USER, backup_time="off")
    assert settings.db_path == cli_db
    with TestClient(create_app(settings)) as running:
        running.post(
            "/api/settings/devices",
            json={
                "name": "LAPTOP",
                "device_type": "laptop",
                "network_location": "home",
                "lan_ip": "192.168.0.7",
            },
            headers=WRITE,
        )

        assert cli.main(["restore", backup_file]) == 1

        assert "stop it first" in capsys.readouterr().err
        assert list(cli_db.parent.glob("*before-restore*")) == []
        names_now = [d["name"] for d in running.get("/api/settings/devices").json()["devices"]]
        assert names_now == ["DESKTOP", "LAPTOP"]

    # Stopped: the same command goes through.
    assert cli.main(["restore", backup_file]) == 0
    assert device_names(cli_db) == ["DESKTOP"]


def test_restore_is_refused_while_something_answers_on_the_server_port(cli_db, monkeypatch, capsys):
    backup_file = take_backup(cli_db)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        monkeypatch.setenv("DEVICEHUB_PORT", str(listener.getsockname()[1]))

        assert cli.main(["restore", backup_file]) == 1

    assert "listening" in capsys.readouterr().err
    assert list(cli_db.parent.glob("*before-restore*")) == []


def test_restore_refuses_a_file_that_is_not_a_good_backup(cli_db, tmp_path, capsys):
    before = cli_db.read_bytes()
    junk = tmp_path / "devicehub-20261114-0330.db"
    junk.write_bytes(b"not a database at all" * 200)
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()

    assert cli.main(["restore", str(junk)]) == 1
    assert "integrity check" in capsys.readouterr().err
    assert cli.main(["restore", str(empty)]) == 1
    assert "not a DeviceHub database" in capsys.readouterr().err
    assert cli.main(["restore", str(tmp_path / "missing.db")]) == 1
    assert cli.main(["restore", str(cli_db)]) == 1

    assert cli_db.read_bytes() == before
    assert list(cli_db.parent.glob("*before-restore*")) == []
    assert not cli_db.with_name("devicehub.db.restoring").exists()


# ---------- the copy: verified content, leftovers, "copying" ----------


def test_a_copy_with_the_right_size_but_wrong_content_is_refused(client, tmp_path, monkeypatch):
    nas = tmp_path / "nas"
    nas.mkdir()
    real_copy = backup_module.shutil.copyfile

    def corrupting_copy(source, target):
        real_copy(source, target)
        with open(target, "r+b") as file:  # one byte flipped, size unchanged
            file.seek(100)
            byte = file.read(1)
            file.seek(100)
            file.write(bytes([byte[0] ^ 0xFF]))

    monkeypatch.setattr(backup_module.shutil, "copyfile", corrupting_copy)
    service = make_service(
        client, Clock(local(2026, 11, 14, 3, 30)), is_mount=lambda _p: True, backup_copy_dir=nas
    )

    row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)

    assert (row.status, row.copy_status) == (BACKUP_SUCCEEDED, COPY_FAILED)
    assert "內容" in row.error_message
    # Neither a final name nor a temporary file is left on the share.
    assert names(nas) == []


def test_temporary_files_left_by_an_earlier_copy_are_removed(client, tmp_path):
    nas = tmp_path / "nas"
    nas.mkdir()
    (nas / "devicehub-20261101-0330.db.tmp").write_bytes(b"half a backup")
    (nas / "devicehub-20261102-0330-2.db.tmp").write_bytes(b"")
    (nas / "someone-elses.tmp").write_bytes(b"")
    service = make_service(
        client, Clock(local(2026, 11, 14, 3, 30)), is_mount=lambda _p: True, backup_copy_dir=nas
    )

    row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)

    assert row.copy_status == COPY_SUCCEEDED
    assert names(nas) == [row.file_name, "someone-elses.tmp"]


def test_the_record_says_copying_while_the_copy_runs(client, tmp_path):
    nas, release, is_mount = _hung_share(tmp_path)
    service = make_service(
        client,
        Clock(local(2026, 11, 14, 3, 30)),
        is_mount=is_mount,
        backup_copy_dir=nas,
        backup_copy_timeout_s=60,
    )
    got = []
    runner = threading.Thread(target=lambda: got.append(service.run(BACKUP_MANUAL, DEV_USER)))
    try:
        runner.start()
        deadline = time.monotonic() + 10
        while service._copy_job is None and time.monotonic() < deadline:
            time.sleep(0.01)
        (saved,) = rows(client)
        assert (saved.status, saved.copy_status, saved.error_message) == (
            BACKUP_SUCCEEDED,
            "copying",
            None,
        )
        body = client.get(URL).json()
        assert body["latest"]["copy_status"] == "copying"
    finally:
        release.set()
        runner.join(10)
    ((row, _),) = got
    assert row.copy_status == COPY_SUCCEEDED
    assert rows(client)[0].copy_status == COPY_SUCCEEDED


def test_a_copy_left_copying_by_a_crash_is_failed_at_the_next_start(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        with first.app.state.session_factory.begin() as session:
            session.add(
                Backup(
                    started_at=local(2026, 11, 14, 3, 30),
                    finished_at=local(2026, 11, 14, 3, 30),
                    trigger=BACKUP_SCHEDULED,
                    requested_by=BACKUP_SCHEDULER,
                    status=BACKUP_SUCCEEDED,
                    file_name="devicehub-20261114-0330.db",
                    size_bytes=1,
                    copy_status="copying",
                )
            )

    with TestClient(create_app(settings)) as second:
        (row,) = rows(second)
    assert (row.status, row.copy_status) == (BACKUP_SUCCEEDED, COPY_FAILED)
    assert row.error_message == backup_module.COPY_UNFINISHED


# ---------- P3-26, P3-27, P3-29, P3-58 ----------

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


def test_a_prune_error_on_the_share_does_not_fail_a_finished_copy(
    client, tmp_path, monkeypatch, caplog
):
    nas = tmp_path / "nas"
    nas.mkdir()

    def broken(*_args, **_kwargs):
        raise PermissionError("share is read-only for deletes")

    real_prune = backup_module.prune

    def prune(directory, keep, protect=None):
        if directory == nas:
            return broken()
        return real_prune(directory, keep, protect)

    monkeypatch.setattr(backup_module, "prune", prune)
    service = make_service(
        client, Clock(local(2026, 11, 14, 3, 30)), is_mount=lambda _p: True, backup_copy_dir=nas
    )

    row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)

    assert (row.status, row.copy_status, row.error_message) == (
        BACKUP_SUCCEEDED,
        COPY_SUCCEEDED,
        None,
    )
    assert (nas / row.file_name).is_file()
    assert "could not remove old backup copies" in caplog.text


@posix_only
def test_the_copy_is_never_readable_by_others_even_while_written(client, tmp_path, monkeypatch):
    nas = tmp_path / "nas"
    nas.mkdir()
    source = snapshot(
        client.app.state.settings.db_path, tmp_path / "local", datetime(2026, 11, 14, 3, 30)
    )
    modes = []
    real_fsync = backup_module.fsync_file

    def watching(path):
        modes.append(stat.S_IMODE(path.stat().st_mode))
        real_fsync(path)

    monkeypatch.setattr(backup_module, "fsync_file", watching)
    old = os.umask(0)  # the loosest umask: only the creation mode protects the file
    try:
        backup_module.copy_backup(source, nas, 5, is_mount=lambda _p: True)
    finally:
        os.umask(old)

    assert modes == [0o600]
    assert stat.S_IMODE((nas / source.name).stat().st_mode) == 0o600


@posix_only
def test_backup_directory_is_700_and_files_are_600(client):
    service = make_service(client, Clock(local(2026, 11, 14, 3, 30)))

    row, _ = service.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)

    directory = backup_dir(client)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / row.file_name).stat().st_mode) == 0o600


def test_a_backup_dated_in_the_future_does_not_count_as_todays(client):
    clock = Clock(local(2026, 11, 15, 3, 30))
    service = make_service(client, clock)
    assert service.run_if_due() is not None  # made while the clock was a day ahead

    clock.now = local(2026, 11, 14, 3, 31)  # the clock is corrected
    fresh = make_service(client, clock)  # nothing remembered in memory
    assert fresh.due() is True
    assert fresh.run_if_due() is not None

    # And that one counts: not due again today.
    clock.now = local(2026, 11, 14, 20, 0)
    assert make_service(client, clock).due() is False


def test_a_backup_a_moment_ahead_of_the_clock_still_counts(client):
    clock = Clock(local(2026, 11, 14, 3, 30))
    service = make_service(client, clock)
    assert service.run_if_due() is not None

    clock.now -= timedelta(minutes=2)  # small step back, inside the tolerance
    assert make_service(client, clock).due() is False
