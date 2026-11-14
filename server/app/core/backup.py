"""Daily database backups (plan 11.5, 9.11).

A backup is a snapshot taken with SQLite's online backup API, never a copy of
the live file: it is consistent even while the server writes (WAL mode). It is
written under a temporary name, has to pass `PRAGMA integrity_check`, and only
then gets its final name `devicehub-YYYYMMDD-HHMM.db` (local time), so a file
with that name is always a complete, checked backup.

With DEVICEHUB_BACKUP_COPY_DIR set, each backup is also copied there. That
directory is the mount point of a NAS share: when nothing is mounted on it the
copy fails without writing, so backups never land on the microSD card by
accident. A failed copy does not fail the local backup.

Only one backup runs at a time. The result of each is a row in `backups`.
"""

import asyncio
import logging
import os
import re
import shutil
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from app.config import Settings
from app.core.audit import record
from app.core.history import local_midnight
from app.core.timeutil import utcnow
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
    Backup,
)

log = logging.getLogger(__name__)

# devicehub-20261114-0330.db; a second backup in the same minute gets "-2".
FILE_PATTERN = re.compile(r"^devicehub-(\d{8})-(\d{4})(?:-(\d+))?\.db$")
TMP_NAME = "devicehub-backup.tmp"

# The dashboard warns when the newest successful backup is older than this:
# a day, plus room for a backup that runs a little late.
STALE_AFTER = timedelta(hours=26)
# After a failed scheduled backup, wait this long before trying again.
RETRY_AFTER = timedelta(hours=1)
# How often the loop looks whether the daily backup is due.
TICK_S = 60

AUDIT_SUBJECT = "資料庫備份"


class BackupError(Exception):
    """The message is shown on the 設定 page."""


@dataclass(frozen=True)
class BackupFile:
    name: str
    size_bytes: int
    modified_at: datetime


@dataclass(frozen=True)
class BackupStatus:
    latest: Backup | None
    last_success_at: datetime | None
    stale: bool
    running: bool
    files: list[BackupFile]
    copy_configured: bool
    schedule_time: str | None
    keep: int


def _chmod(path: Path, mode: int) -> None:
    # Network shares (and Windows) may not take POSIX modes; the backup is still good.
    with suppress(OSError):
        path.chmod(mode)


def _describe(exc: Exception) -> str:
    return str(exc) if isinstance(exc, BackupError) else f"{type(exc).__name__}: {exc}"


def integrity_problem(path: Path) -> str | None:
    """None when `PRAGMA integrity_check` says "ok", else what it reported.

    Opened read-only, so checking never changes the file.
    """
    uri = f"{path.resolve().as_uri()}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            found = [str(row[0]) for row in conn.execute("PRAGMA integrity_check")]
    except sqlite3.Error as exc:
        return str(exc)
    return None if found == ["ok"] else "; ".join(found[:3])


def _sort_key(name: str) -> tuple[str, str, int]:
    day, minute, serial = FILE_PATTERN.match(name).groups()
    return day, minute, int(serial or 1)


def list_backups(directory: Path) -> list[Path]:
    """Finished backups in a directory, newest first. Other files are ignored."""
    if not directory.is_dir():
        return []
    found = [p for p in directory.iterdir() if FILE_PATTERN.match(p.name) and p.is_file()]
    return sorted(found, key=lambda p: _sort_key(p.name), reverse=True)


def prune(directory: Path, keep: int) -> int:
    """Delete all but the newest `keep` backups. Returns how many were deleted."""
    old = list_backups(directory)[keep:]
    for path in old:
        path.unlink()
    return len(old)


def _free_name(directory: Path, stamp: datetime) -> Path:
    base = stamp.strftime("devicehub-%Y%m%d-%H%M")
    path = directory / f"{base}.db"
    serial = 1
    while path.exists():
        serial += 1
        path = directory / f"{base}-{serial}.db"
    return path


def _remove_temp(tmp: Path) -> None:
    for path in (
        tmp,
        *(tmp.with_name(tmp.name + suffix) for suffix in ("-journal", "-wal", "-shm")),
    ):
        with suppress(OSError):
            path.unlink()


def snapshot(db_path: Path, directory: Path, stamp: datetime) -> Path:
    """Write a checked snapshot of the database into `directory`.

    `stamp` is the local time that goes into the file name. On any failure the
    temporary file is removed and nothing else in the directory changes.
    """
    if not db_path.is_file():
        raise BackupError(f"找不到資料庫 {db_path}")
    directory.mkdir(parents=True, exist_ok=True)
    # Backups hold device details, the audit trail and token hashes.
    _chmod(directory, 0o700)
    tmp = directory / TMP_NAME
    _remove_temp(tmp)
    try:
        with (
            closing(sqlite3.connect(db_path)) as source,
            closing(sqlite3.connect(tmp)) as target,
        ):
            _chmod(tmp, 0o600)
            source.backup(target)
            # The snapshot inherits WAL mode from the source. Switch it back so
            # the backup is one self-contained file with no -wal beside it.
            target.execute("PRAGMA journal_mode=DELETE")
        problem = integrity_problem(tmp)
        if problem is not None:
            raise BackupError(f"備份沒有通過完整性檢查：{problem}")
        final = _free_name(directory, stamp)
        os.replace(tmp, final)
    except BaseException:
        _remove_temp(tmp)
        raise
    return final


def copy_backup(
    source: Path, copy_dir: Path, keep: int, is_mount: Callable[[str], bool] = os.path.ismount
) -> None:
    """Copy a finished backup to the second location and prune there."""
    if not is_mount(str(copy_dir)):
        raise BackupError(f"{copy_dir} 不是掛載點（NAS 沒有掛載？），沒有寫入複本")
    tmp = copy_dir / (source.name + ".tmp")
    try:
        shutil.copyfile(source, tmp)
        if tmp.stat().st_size != source.stat().st_size:
            raise BackupError("複本的大小與本機備份不符")
        _chmod(tmp, 0o600)
        os.replace(tmp, copy_dir / source.name)
    except BaseException:
        with suppress(OSError):
            tmp.unlink()
        raise
    prune(copy_dir, keep)


class BackupService:
    """Runs backups one at a time and answers what the 設定 page asks.

    `run` blocks: call it from a worker thread. `clock` and `is_mount` are
    replaceable so tests can pick the time and stand in for a mounted share.
    """

    def __init__(
        self,
        settings: Settings,
        session_factory,
        *,
        clock: Callable[[], datetime] = utcnow,
        is_mount: Callable[[str], bool] = os.path.ismount,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self.clock = clock
        self.is_mount = is_mount
        self._lock = threading.Lock()
        # Local day known to have a successful backup: saves asking the database every tick.
        self._done_day: date | None = None

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def wait(self) -> None:
        """Return once no backup is running."""
        with self._lock:
            pass

    def latest(self) -> Backup | None:
        with self._session_factory() as session:
            return session.scalar(
                select(Backup).order_by(Backup.started_at.desc(), Backup.id.desc()).limit(1)
            )

    def run(self, trigger: str, requested_by: str) -> tuple[Backup | None, bool]:
        """Make a backup now. Returns its record and whether this call made it.

        While another backup is running no second one starts: the call waits
        for that one and returns its record instead.
        """
        if not self._lock.acquire(blocking=False):
            self.wait()
            return self.latest(), False
        try:
            return self._run(trigger, requested_by), True
        finally:
            self._lock.release()

    def _run(self, trigger: str, requested_by: str) -> Backup:
        settings = self._settings
        started = self.clock()
        local = started.astimezone(settings.tz)
        directory = settings.backup_path
        row = Backup(
            started_at=started,
            trigger=trigger,
            requested_by=requested_by,
            status=BACKUP_FAILED,
            copy_status=COPY_SKIPPED,
        )
        final: Path | None = None
        try:
            final = snapshot(settings.db_path, directory, local)
            row.file_name = final.name
            row.size_bytes = final.stat().st_size
            row.status = BACKUP_SUCCEEDED
        except Exception as exc:
            log.exception("database backup failed")
            row.error_message = _describe(exc)[:500]

        if final is not None:
            try:
                prune(directory, settings.backup_keep)
            except OSError:
                log.warning("could not remove old backups in %s", directory, exc_info=True)
            if settings.backup_copy_dir is not None:
                try:
                    copy_backup(
                        final, settings.backup_copy_dir, settings.backup_keep, self.is_mount
                    )
                    row.copy_status = COPY_SUCCEEDED
                except Exception as exc:
                    log.warning("backup copy to %s failed: %s", settings.backup_copy_dir, exc)
                    row.copy_status = COPY_FAILED
                    row.error_message = f"複本：{_describe(exc)}"[:500]

        row.finished_at = self.clock()
        with self._session_factory.begin() as session:
            session.add(row)
            if trigger == BACKUP_MANUAL:
                # Same transaction as the result, like every other audit entry.
                detail = row.file_name or f"失敗：{row.error_message}"[:255]
                record(session, requested_by, AUDIT_BACKUP_REQUESTED, AUDIT_SUBJECT, detail)
        if row.status == BACKUP_SUCCEEDED:
            self._done_day = local.date()
            log.info(
                "database backup %s (%d bytes, copy %s)",
                row.file_name,
                row.size_bytes,
                row.copy_status,
            )
        return row

    def due(self) -> bool:
        """Whether the daily backup should run now.

        Yes once today's backup time has passed and today has no successful
        backup yet, whoever asked for it. That covers both the normal run and
        catching up after the server was off at the scheduled time.
        """
        settings = self._settings
        at = settings.backup_clock
        if at is None:
            return False
        now = self.clock()
        local = now.astimezone(settings.tz)
        today = local.date()
        if self._done_day == today or local.time() < at:
            return False
        with self._session_factory() as session:
            done = session.scalar(
                select(Backup.id)
                .where(
                    Backup.status == BACKUP_SUCCEEDED,
                    Backup.started_at >= local_midnight(today, settings.tz),
                )
                .limit(1)
            )
            if done is not None:
                self._done_day = today
                return False
            last = session.scalar(
                select(Backup)
                .where(Backup.trigger == BACKUP_SCHEDULED)
                .order_by(Backup.started_at.desc(), Backup.id.desc())
                .limit(1)
            )
        # A backup that keeps failing is retried hourly, not on every tick.
        recently_failed = (
            last is not None
            and last.status == BACKUP_FAILED
            and timedelta(0) <= now - last.finished_at < RETRY_AFTER
        )
        return not recently_failed

    def run_if_due(self) -> Backup | None:
        if not self.due():
            return None
        return self.run(BACKUP_SCHEDULED, BACKUP_SCHEDULER)[0]

    def status(self) -> BackupStatus:
        settings = self._settings
        now = self.clock()
        with self._session_factory() as session:
            latest = session.scalar(
                select(Backup).order_by(Backup.started_at.desc(), Backup.id.desc()).limit(1)
            )
            last_success_at = session.scalar(
                select(Backup.finished_at)
                .where(Backup.status == BACKUP_SUCCEEDED)
                .order_by(Backup.finished_at.desc())
                .limit(1)
            )
        stale = (
            latest is None
            or latest.status == BACKUP_FAILED
            or last_success_at is None
            or now - last_success_at > STALE_AFTER
        )
        files = []
        for path in list_backups(settings.backup_path):
            with suppress(OSError):  # pruned between listing and stat
                info = path.stat()
                files.append(
                    BackupFile(path.name, info.st_size, datetime.fromtimestamp(info.st_mtime, UTC))
                )
        return BackupStatus(
            latest=latest,
            last_success_at=last_success_at,
            stale=stale,
            running=self.running,
            files=files,
            copy_configured=settings.backup_copy_dir is not None,
            schedule_time=None if settings.backup_clock is None else settings.backup_time,
            keep=settings.backup_keep,
        )


async def backup_loop(state) -> None:
    while True:
        try:
            await asyncio.to_thread(state.backups.run_if_due)
        except Exception:
            log.exception("backup check failed")
        await asyncio.sleep(TICK_S)
