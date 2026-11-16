"""SQLite engine, schema migrations and whole-database copies."""

import logging
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.config import SERVER_DIR

log = logging.getLogger(__name__)

# `<database>.before-upgrade-<revision>`: the database as it was before the
# schema was upgraded from that revision. Only the newest few are kept.
BEFORE_UPGRADE = ".before-upgrade-"
BEFORE_UPGRADE_KEEP = 2
# Written by `devicehub-admin restore`, see app/cli.py.
RESTORING = ".restoring"
BEFORE_RESTORE = ".before-restore-"


def make_engine(database_url: str) -> Engine:
    engine = create_engine(database_url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        # WAL + NORMAL: fewer forced syncs to the microSD card. A power cut can
        # lose the last transaction but cannot corrupt the database (plan 4.4).
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


# ---------- files ----------


def sqlite_path(database_url: str) -> Path | None:
    """The database file behind a sqlite:/// URL, None for anything else."""
    if not database_url.startswith("sqlite:///"):
        return None
    path = database_url.removeprefix("sqlite:///")
    return None if path in ("", ":memory:") else Path(path)


def fsync_file(path: Path) -> None:
    # Opened for writing: Windows refuses to flush a read-only handle.
    with path.open("r+b") as handle:
        os.fsync(handle.fileno())


def fsync_dir(path: Path) -> None:
    """Make renames and deletions in `path` durable. A no-op on Windows."""
    if sys.platform == "win32":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def copy_database(source: sqlite3.Connection, target: Path) -> None:
    """Write a complete, self-contained copy of `source` to `target`.

    Uses SQLite's backup API, so whatever is still in the source's -wal is
    included. The copy is switched to rollback-journal mode: it is one file
    that needs no -wal or -shm beside it. It is flushed to disk before this
    returns. `target` must not exist yet; the caller renames it into place.
    """
    with closing(sqlite3.connect(target)) as copy:
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass  # Network shares (and Windows) may not take POSIX modes.
        source.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")
    fsync_file(target)


def interrupted_restore(db_path: Path) -> list[Path]:
    """Files an interrupted restore left while the database itself is missing.

    Empty when the database exists or nothing is left over. Starting on a
    missing database would silently create an empty one beside them.
    """
    if db_path.exists():
        return []
    restoring = db_path.with_name(db_path.name + RESTORING)
    found = [restoring] if restoring.exists() else []
    found += sorted(db_path.parent.glob(db_path.name + BEFORE_RESTORE + "*"))
    return found


def interrupted_restore_message(db_path: Path, leftovers: list[Path]) -> str:
    names = ", ".join(p.name for p in leftovers)
    return (
        f"{db_path} is missing, but {db_path.parent} holds what a restore left behind "
        f"({names}). Finish it with `devicehub-admin restore <backup file>` (the same "
        "backup again, or a devicehub.db.before-restore-<time> file to go back). To start "
        "with an empty database instead, move those files out of that directory first."
    )


# ---------- migrations ----------


def alembic_config(database_url: str) -> Config:
    config = Config(str(SERVER_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def head_revision() -> str:
    return ScriptDirectory.from_config(alembic_config("sqlite://")).get_current_head()


def has_tables(db_path: Path) -> bool:
    """Whether the file holds any table. A missing or empty file holds none."""
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return False
    with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        return (
            conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'").fetchone() is not None
        )


def current_revision(db_path: Path) -> str | None:
    """The schema revision recorded in the database, read-only; None if there is none."""
    if not has_tables(db_path):
        return None
    with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        known = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alembic_version'"
        ).fetchone()
        if known is None:
            return None
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return row[0] if row else None


def _snapshot_before_upgrade(db_path: Path, revision: str) -> Path:
    """Copy the database aside before its schema changes from `revision`.

    A migration that keeps failing makes systemd restart the server every few
    seconds. An existing snapshot for the same revision that is newer than the
    database (and its -wal) is the same data, so it is kept instead of
    writing the whole database to the microSD card again on every attempt.
    """
    target = db_path.with_name(db_path.name + BEFORE_UPGRADE + revision)
    wal = db_path.with_name(db_path.name + "-wal")
    newest_change = max(p.stat().st_mtime for p in (db_path, wal) if p.exists())
    if target.is_file() and target.stat().st_mtime >= newest_change:
        return target
    tmp = db_path.with_name(db_path.name + ".before-upgrade.tmp")
    tmp.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(db_path)) as source:
            copy_database(source, tmp)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    fsync_dir(db_path.parent)
    old = sorted(
        db_path.parent.glob(db_path.name + BEFORE_UPGRADE + "*"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for path in old[BEFORE_UPGRADE_KEEP:]:
        path.unlink(missing_ok=True)
    return target


def run_migrations(database_url: str) -> None:
    """Upgrade the schema to the latest revision.

    The caller holds the database lock (core/dblock.py). Each migration runs
    in its own transaction (alembic/env.py): one that fails leaves the schema
    at the previous revision. An existing database that is not at the latest
    revision is first copied to <database>.before-upgrade-<revision>.
    """
    db_path = sqlite_path(database_url)
    if db_path is not None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        revision = current_revision(db_path)
        if revision is not None and revision != head_revision():
            try:
                kept = _snapshot_before_upgrade(db_path, revision)
            except (OSError, sqlite3.Error) as exc:
                raise RuntimeError(
                    f"could not copy {db_path} aside before upgrading its schema, "
                    f"nothing changed: {exc}"
                ) from exc
            log.info("upgrading the schema from %s; the old database is in %s", revision, kept)
    command.upgrade(alembic_config(database_url), "head")
