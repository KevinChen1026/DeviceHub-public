"""Daily database backups (plan 11.5, 9.11).

A backup is a snapshot taken with SQLite's online backup API, never a copy of
the live file: it is consistent even while the server writes (WAL mode). It is
written under a temporary name, has to pass `PRAGMA integrity_check`, and only
then gets its final name `devicehub-YYYYMMDD-HHMM.db` (local time), so a file
with that name is always a complete, checked backup.

With DEVICEHUB_BACKUP_COPY_DIR set, each backup is also copied there. That
directory is the mount point of a NAS share: when nothing is mounted on it the
copy fails without writing, so backups never land on the microSD card by
accident. A failed copy does not fail the local backup. The local backup is
recorded first, with the copy as "copying"; the copy runs in its own thread
and is given DEVICEHUB_BACKUP_COPY_TIMEOUT_S, so a hung mount is recorded as a
failed copy instead of stalling backups or the service stop. A copy counts only
once its content, read back from the share, matches the local backup.

Only one backup runs at a time. The result of each is a row in `backups`.
"""

import asyncio
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select, update

from app.config import Settings
from app.core.audit import record
from app.core.history import local_midnight
from app.core.timeutil import utcnow
from app.database import copy_database, fsync_dir, fsync_file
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
from app.models.backup import COPY_RUNNING

log = logging.getLogger(__name__)

# devicehub-20261114-0330.db; a second backup in the same minute gets "-2".
FILE_PATTERN = re.compile(r"^devicehub-(\d{8})-(\d{4})(?:-(\d+))?\.db$")
TMP_NAME = "devicehub-backup.tmp"

# The dashboard warns when the newest successful backup is older than this:
# a day, plus room for a backup that runs a little late.
STALE_AFTER = timedelta(hours=26)
# After a failed scheduled backup, wait this long before trying again.
RETRY_AFTER = timedelta(hours=1)
# A backup record this far ahead of the clock was written under a wrong clock.
CLOCK_TOLERANCE = timedelta(minutes=5)
# How often the loop looks whether the daily backup is due.
TICK_S = 60

AUDIT_SUBJECT = "資料庫備份"


# What a record still saying "copying" at startup gets: the server stopped
# before the copy's result could be written.
COPY_UNFINISHED = "複本：複製沒有完成（伺服器在複製途中停止）"
# Read size when hashing a backup and its copy.
HASH_CHUNK = 1024 * 1024


class BackupError(Exception):
    """The message is shown on the 設定 page."""


@dataclass(eq=False)
class _CopyJob:
    """One copy to the second location. Fields change under BackupService._result_lock."""

    row_id: int
    thread: threading.Thread | None = None
    done: threading.Event = field(default_factory=threading.Event)
    # (copy_status, error_message) once the copy has ended.
    result: tuple[str, str | None] | None = None
    finished_at: datetime | None = None
    # The backup stopped waiting and recorded a failure first.
    abandoned: bool = False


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


def prune(directory: Path, keep: int, protect: Path | None = None) -> int:
    """Delete all but the newest `keep` backups. Returns how many were deleted.

    "Newest" is by the local time in the name, the same order the 設定 page
    lists them in. File times would be no better: they come from the same
    clock. Either order can be wrong when the clock was behind or the timezone
    changed, so `protect`, the backup just written, is never deleted and takes
    one of the `keep` places whatever its name says; the rest go by name.
    """
    found = list_backups(directory)
    others = [p for p in found if protect is None or p.name != protect.name]
    if len(others) < len(found):
        keep -= 1
    found = others
    old = found[max(keep, 0) :]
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
        with closing(sqlite3.connect(db_path)) as source:
            # One self-contained file (no -wal beside it), on disk before the
            # rename: a power cut cannot leave a final name on a partial file.
            copy_database(source, tmp)
        problem = integrity_problem(tmp)
        if problem is not None:
            raise BackupError(f"備份沒有通過完整性檢查：{problem}")
        final = _free_name(directory, stamp)
        os.replace(tmp, final)
    except BaseException:
        _remove_temp(tmp)
        raise
    with suppress(OSError):
        fsync_dir(directory)
    return final


def _sha256(path: Path, uncached: bool = False) -> str:
    """SHA-256 of a file. `uncached`: ask the system to drop what it has cached
    of the file first, so a file on a network share is read back from the
    server rather than from this machine's memory (Linux; elsewhere a no-op)."""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        if uncached and hasattr(os, "posix_fadvise"):
            with suppress(OSError):
                os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        while chunk := file.read(HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _is_copy_temp(name: str) -> bool:
    return name.endswith(".tmp") and FILE_PATTERN.match(name.removesuffix(".tmp")) is not None


def remove_stale_temps(copy_dir: Path) -> int:
    """Delete `devicehub-*.db.tmp` files a failed or killed copy left behind.

    Only one copy runs at a time (BackupService), so none of them is in use.
    Other files in the directory are not touched. Returns how many went.
    """
    removed = 0
    for path in copy_dir.iterdir():
        if _is_copy_temp(path.name):
            with suppress(OSError):
                path.unlink()
                removed += 1
    return removed


def copy_backup(
    source: Path, copy_dir: Path, keep: int, is_mount: Callable[[str], bool] = os.path.ismount
) -> None:
    """Copy a finished backup to the second location and prune there.

    The copy is synced, then read back and compared with the local backup by
    SHA-256 before it gets its final name. That costs one more read of the
    file over the network (a few seconds for ~100 MB on the Pi), inside the
    copy timeout. Every step may block for as long as the share does (a hung
    NFS or SMB mount): BackupService runs this in a thread of its own.
    """
    if not is_mount(str(copy_dir)):
        raise BackupError(f"{copy_dir} 不是掛載點（NAS 沒有掛載？），沒有寫入複本")
    stale = remove_stale_temps(copy_dir)
    if stale:
        log.info("removed %d unfinished backup copy file(s) from %s", stale, copy_dir)
    tmp = copy_dir / (source.name + ".tmp")
    final = copy_dir / source.name
    try:
        # Created private before any content is written: a mode set afterwards
        # would leave the data readable under the default umask in between.
        # copyfile then overwrites the file in place and keeps its mode.
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
        os.close(os.open(tmp, flags, 0o600))
        shutil.copyfile(source, tmp)
        # A share may ignore the mode given above; Windows has no such modes.
        _chmod(tmp, 0o600)
        fsync_file(tmp)
        if tmp.stat().st_size != source.stat().st_size:
            raise BackupError("複本的大小與本機備份不符")
        if _sha256(tmp, uncached=True) != _sha256(source):
            raise BackupError("複本的內容與本機備份不符（讀回比對 SHA-256 不同）")
        os.replace(tmp, final)
    except BaseException:
        with suppress(OSError):
            tmp.unlink()
        raise
    # Shares do not all support syncing a directory; the file itself is synced.
    with suppress(OSError):
        fsync_dir(copy_dir)
    # The copy is complete and checked; failing to tidy up the share is not a
    # failed copy.
    try:
        prune(copy_dir, keep, protect=final)
    except OSError:
        log.warning("could not remove old backup copies in %s", copy_dir, exc_info=True)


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
        # A failed backup whose record could not be written either: retried
        # after RETRY_AFTER like a recorded one.
        self._unrecorded_failure_at: datetime | None = None
        # The latest copy to the second location; its thread may outlive the
        # backup that started it when the share hangs.
        self._copy_job: _CopyJob | None = None
        # Orders a copy's result against giving up on it and against shutdown.
        self._result_lock = threading.Lock()
        self._stopping = threading.Event()

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def wait(self, timeout: float | None = None) -> bool:
        """Return once no backup is running; False when `timeout` passed first."""
        if not self._lock.acquire(timeout=-1 if timeout is None else timeout):
            return False
        self._lock.release()
        return True

    def begin_shutdown(self) -> None:
        """Stop waiting for copies and stop recording their results.

        A running backup still finishes its local snapshot and record; it then
        records a copy that has not finished as failed instead of waiting for
        it. A copy thread stuck on the share is left behind: it is a daemon
        thread and does not touch the database any more.
        """
        with self._result_lock:
            self._stopping.set()

    def settle_unfinished(self) -> int:
        """Mark copies a previous run of the server left as "copying" as failed.

        Call at startup, before any backup runs. Returns how many.
        """
        with self._session_factory.begin() as session:
            result = session.execute(
                update(Backup)
                .where(Backup.copy_status == COPY_RUNNING)
                .values(copy_status=COPY_FAILED, error_message=COPY_UNFINISHED)
            )
            return result.rowcount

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

        copy_dir = settings.backup_copy_dir
        if final is not None:
            try:
                prune(directory, settings.backup_keep, protect=final)
            except OSError:
                log.warning("could not remove old backups in %s", directory, exc_info=True)
            if copy_dir is not None:
                # Until the copy ends. If this process never learns how it
                # ended, settle_unfinished() closes it at the next start.
                row.copy_status = COPY_RUNNING

        # The local backup is recorded before the copy starts: a share that
        # hangs cannot keep it from being written.
        row.finished_at = self.clock()
        try:
            with self._session_factory.begin() as session:
                session.add(row)
                if trigger == BACKUP_MANUAL:
                    # Same transaction as the result, like every other audit entry.
                    detail = row.file_name or f"失敗：{row.error_message}"[:255]
                    record(session, requested_by, AUDIT_BACKUP_REQUESTED, AUDIT_SUBJECT, detail)
        except Exception:
            # due() looks in the database for today's backup and for a recent
            # failure. Without a record it would see neither and run again on
            # every tick, and every successful run pushes one more older daily
            # backup out (prune above). Remember the outcome here instead.
            if row.status == BACKUP_SUCCEEDED:
                self._done_day = local.date()
            else:
                self._unrecorded_failure_at = row.finished_at
            log.error("could not record backup %s in the database", row.file_name or "(failed)")
            raise
        if final is not None and copy_dir is not None:
            self._copy(row, final, copy_dir)
        if row.status == BACKUP_SUCCEEDED:
            self._done_day = local.date()
            log.info(
                "database backup %s (%d bytes, copy %s)",
                row.file_name,
                row.size_bytes,
                row.copy_status,
            )
        return row

    # ---------- the second copy ----------

    def _copy(self, row: Backup, final: Path, copy_dir: Path) -> None:
        """Copy `final` to the share, waiting a bounded time for it.

        The copy runs in a daemon thread of its own: a thread blocked on a hung
        mount cannot be cancelled, so it is never waited for without a limit.
        Whatever is known when the wait ends goes into `row` and the database.
        """
        previous = self._copy_job
        if previous is not None and previous.thread.is_alive():
            log.warning("backup copy to %s skipped: the previous copy has not ended", copy_dir)
            self._give_up(
                None,
                row,
                f"複本：上一次複製到 {copy_dir} 還沒有結束（NAS 掛載卡住？），這次沒有複製",
            )
            return
        job = _CopyJob(row.id)
        job.thread = threading.Thread(
            target=self._copy_worker,
            args=(job, final, copy_dir),
            name="devicehub-backup-copy",
            daemon=True,
        )
        self._copy_job = job
        job.thread.start()

        timeout = self._settings.backup_copy_timeout_s
        deadline = time.monotonic() + timeout
        while not job.done.wait(max(0.0, min(0.2, deadline - time.monotonic()))):
            if self._stopping.is_set():
                self._give_up(job, row, "複本：服務停止時還沒有複製完")
                return
            if time.monotonic() >= deadline:
                log.warning("backup copy to %s did not end within %g s", copy_dir, timeout)
                self._give_up(
                    job,
                    row,
                    f"複本：複製到 {copy_dir} 超過 {timeout:g} 秒沒有完成（NAS 掛載卡住？）",
                )
                return
        row.copy_status, row.error_message = job.result
        row.finished_at = job.finished_at

    def _give_up(self, job: "_CopyJob | None", row: Backup, message: str) -> None:
        with self._result_lock:
            if job is not None and job.result is not None:
                # It ended after all, and has recorded its own result.
                row.copy_status, row.error_message = job.result
                row.finished_at = job.finished_at
                return
            if job is not None:
                job.abandoned = True
            row.copy_status, row.error_message = COPY_FAILED, message[:500]
            row.finished_at = self.clock()
            self._record_copy(row.id, row.copy_status, row.error_message, row.finished_at)

    def _copy_worker(self, job: "_CopyJob", final: Path, copy_dir: Path) -> None:
        try:
            copy_backup(final, copy_dir, self._settings.backup_keep, self.is_mount)
            result = (COPY_SUCCEEDED, None)
        except Exception as exc:
            log.warning("backup copy to %s failed: %s", copy_dir, exc)
            result = (COPY_FAILED, f"複本：{_describe(exc)}"[:500])
        with self._result_lock:
            job.result = result
            job.finished_at = self.clock()
            if job.abandoned:
                log.warning("backup copy to %s ended late: %s", copy_dir, result[0])
            # After shutdown the engine is gone: the outcome is only logged.
            if not self._stopping.is_set():
                self._record_copy(job.row_id, *result, job.finished_at)
        job.done.set()

    def _record_copy(
        self, row_id: int, status: str, message: str | None, finished_at: datetime
    ) -> None:
        try:
            with self._session_factory.begin() as session:
                saved = session.get(Backup, row_id)
                if saved is not None:  # removed by retention in the meantime
                    saved.copy_status = status
                    saved.error_message = message
                    saved.finished_at = finished_at
        except Exception:
            log.exception("could not record the result of backup copy %d", row_id)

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
        failed_at = self._unrecorded_failure_at
        if failed_at is not None and timedelta(0) <= now - failed_at < RETRY_AFTER:
            return False
        with self._session_factory() as session:
            done = session.scalar(
                select(Backup.id)
                .where(
                    Backup.status == BACKUP_SUCCEEDED,
                    Backup.started_at >= local_midnight(today, settings.tz),
                    # A backup dated ahead of the clock was made while the
                    # clock was wrong; it is not today's backup.
                    Backup.started_at <= now + CLOCK_TOLERANCE,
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
