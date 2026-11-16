"""`devicehub-admin restore` keeps every committed row and is safe to interrupt
(P1-1, P2-10); schema upgrades are snapshotted first and the admin commands
never upgrade on their own (P1-5)."""

import os
import shutil
import socket
import sqlite3
from contextlib import closing

import pytest
from alembic import command
from fastapi.testclient import TestClient

from app import cli
from app.core import dblock
from app.database import (
    _snapshot_before_upgrade,
    alembic_config,
    current_revision,
    head_revision,
    run_migrations,
)
from app.main import create_app
from conftest import make_settings


def _url(path) -> str:
    return f"sqlite:///{path.as_posix()}"


@pytest.fixture
def db(tmp_path, monkeypatch):
    """Where the CLI's database lives; nothing there yet and nothing on its port."""
    path = tmp_path / "data" / "devicehub.db"
    monkeypatch.setenv("DEVICEHUB_DB_PATH", str(path))
    monkeypatch.setenv("DEVICEHUB_HOST", "127.0.0.1")
    # Bound but never listened on, and held until the test ends: nobody else can
    # take the port, and connecting to it is still refused.
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        monkeypatch.setenv("DEVICEHUB_PORT", str(reserved.getsockname()[1]))
        yield path


def _audit_rows(path) -> int:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]


def _with_rows_only_in_the_wal(target, rows: int, scratch) -> None:
    """Write `target` (+ `target`-wal) as a killed server leaves a database:
    the last `rows` audit rows are committed but only in the -wal."""
    source = scratch / "source.db"
    run_migrations(_url(source))
    conn = sqlite3.connect(source)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.executemany(
            "INSERT INTO audit_log (occurred_at, actor, action, subject) "
            "VALUES ('2026-11-14', 'cli', 'device_added', ?)",
            [(str(i),) for i in range(rows)],
        )
        conn.commit()
        target.parent.mkdir(parents=True, exist_ok=True)
        # Copied while still open: nothing was checkpointed into the main file.
        shutil.copyfile(source, target)
        shutil.copyfile(f"{source}-wal", f"{target}-wal")
    finally:
        conn.close()
    assert os.path.getsize(f"{target}-wal") > 0


# ---------- P1-1: nothing in a -wal is lost ----------


def test_restore_keeps_what_is_only_in_the_backups_wal(db, tmp_path, capsys):
    old = tmp_path / "keep" / "devicehub.db.before-restore-20261114-120000"
    _with_rows_only_in_the_wal(old, 499, tmp_path)

    assert cli.main(["restore", str(old)]) == 0

    assert "integrity ok" in capsys.readouterr().out
    assert _audit_rows(db) == 499
    # One file, nothing beside it.
    assert not db.with_name("devicehub.db-wal").exists()


def test_the_previous_database_is_kept_as_one_complete_file(db, tmp_path, capsys):
    _with_rows_only_in_the_wal(db, 250, tmp_path)
    backup = tmp_path / "devicehub-20261114-0330.db"
    run_migrations(_url(backup))

    assert cli.main(["restore", str(backup)]) == 0

    assert _audit_rows(db) == 0
    kept = list(db.parent.glob("devicehub.db.before-restore-*"))
    assert len(kept) == 1
    # Self-contained: copied somewhere else on its own, it still has every row.
    alone = tmp_path / "alone.db"
    shutil.copyfile(kept[0], alone)
    assert _audit_rows(alone) == 250
    with closing(sqlite3.connect(alone)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    # No -wal from the old database is left to be replayed into the new one.
    assert not db.with_name("devicehub.db-wal").exists()
    assert not db.with_name("devicehub.db-shm").exists()
    # And going back gets those rows back.
    capsys.readouterr()
    assert cli.main(["restore", str(kept[0])]) == 0
    assert _audit_rows(db) == 250


def test_a_damaged_database_is_kept_byte_for_byte(db, tmp_path, capsys):
    backup = tmp_path / "devicehub-20261114-0330.db"
    run_migrations(_url(backup))
    db.parent.mkdir(parents=True)
    db.write_bytes(b"this is not a database" * 500)

    assert cli.main(["restore", str(backup)]) == 0

    assert "cannot be read" in capsys.readouterr().out
    kept = list(db.parent.glob("devicehub.db.before-restore-*"))
    assert [p.read_bytes() for p in kept] == [b"this is not a database" * 500]
    assert current_revision(db) == head_revision()


# ---------- P2-10: an interrupted restore never leaves no database ----------


def test_an_interrupted_swap_leaves_the_old_database_in_place(db, tmp_path, monkeypatch):
    run_migrations(_url(db))
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "INSERT INTO audit_log (occurred_at, actor, action, subject) "
            "VALUES ('2026-11-14', 'cli', 'device_added', 'OLD')"
        )
        conn.commit()
    backup = tmp_path / "devicehub-20261114-0330.db"
    run_migrations(_url(backup))
    real_move = cli._move

    def power_cut(source, target):
        if target == db.resolve():
            raise OSError("power cut")
        real_move(source, target)

    monkeypatch.setattr(cli, "_move", power_cut)

    assert cli.main(["restore", str(backup)]) == 1

    assert _audit_rows(db) == 1
    assert not db.with_name("devicehub.db.restoring").exists()


def test_the_server_refuses_to_start_beside_an_unfinished_restore(tmp_path):
    settings = make_settings(tmp_path)
    settings.db_path.with_name("test.db.restoring").write_bytes(b"half a copy")

    with pytest.raises(RuntimeError, match="restore"), TestClient(create_app(settings)):
        pass

    assert not settings.db_path.exists()
    # The lock was given back: a restore can run now.
    dblock.release(dblock.acquire(settings.db_path))


def test_the_server_refuses_to_start_when_only_the_previous_database_is_left(tmp_path):
    # What an older `restore` left when it died between its two renames.
    settings = make_settings(tmp_path)
    aside = tmp_path / "test.db.before-restore-20261114-120000"
    _with_rows_only_in_the_wal(aside, 30, tmp_path)

    with pytest.raises(RuntimeError, match="before-restore"), TestClient(create_app(settings)):
        pass

    assert not settings.db_path.exists()


def test_restore_finishes_what_an_interrupted_one_left(db, tmp_path, capsys):
    # An older version moved the database (with -wal) aside, then died before
    # moving the copy of the backup in.
    aside = db.with_name("devicehub.db.before-restore-20261114-120000")
    _with_rows_only_in_the_wal(aside, 40, tmp_path)
    db.with_name("devicehub.db.restoring").write_bytes(b"half a copy")
    assert cli.main(["list"]) == 1
    assert "restore" in capsys.readouterr().err
    assert not db.exists()

    # Going back to the database as it was:
    assert cli.main(["restore", str(aside)]) == 0

    out = capsys.readouterr().out
    assert "did not finish" in out and "no previous database" in out
    assert _audit_rows(db) == 40
    assert not db.with_name("devicehub.db.restoring").exists()
    assert cli.main(["list"]) == 0


def test_the_server_starts_when_a_leftover_copy_sits_beside_the_database(tmp_path, caplog):
    settings = make_settings(tmp_path)
    run_migrations(settings.database_url)
    settings.db_path.with_name("test.db.restoring").write_bytes(b"half a copy")

    with TestClient(create_app(settings)) as client:
        assert client.get("/health").status_code == 200

    assert "did not finish" in caplog.text


# ---------- P1-5: snapshot before upgrading; the CLI never upgrades ----------


def _at(path, revision: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(_url(path)), revision)


def test_an_existing_database_is_copied_aside_before_its_schema_changes(tmp_path):
    path = tmp_path / "devicehub.db"
    _at(path, "0008")

    run_migrations(_url(path))

    snapshot = tmp_path / "devicehub.db.before-upgrade-0008"
    assert current_revision(snapshot) == "0008"
    assert current_revision(path) == head_revision()
    assert not snapshot.with_name(snapshot.name + "-wal").exists()

    # Already at head: no new snapshot.
    run_migrations(_url(path))
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "devicehub.db",
        "devicehub.db.before-upgrade-0008",
    ]


def test_a_new_database_needs_no_snapshot(tmp_path):
    run_migrations(_url(tmp_path / "devicehub.db"))
    assert [p.name for p in tmp_path.iterdir()] == ["devicehub.db"]


def test_only_the_newest_two_snapshots_are_kept(tmp_path):
    path = tmp_path / "devicehub.db"
    for i, revision in enumerate(("0007", "0008", "0009")):
        (tmp_path / f"devicehub.db.before-upgrade-000{i}").write_bytes(b"old")
        os.utime(tmp_path / f"devicehub.db.before-upgrade-000{i}", (1000 + i, 1000 + i))
        _at(path, revision)
    run_migrations(_url(path))

    kept = sorted(p.name for p in tmp_path.glob("devicehub.db.before-upgrade-*"))
    assert kept == ["devicehub.db.before-upgrade-0002", "devicehub.db.before-upgrade-0009"]


def test_a_snapshot_is_not_rewritten_while_the_database_is_unchanged(tmp_path):
    # A migration that keeps failing restarts the server every few seconds.
    path = tmp_path / "devicehub.db"
    _at(path, "0009")
    first = _snapshot_before_upgrade(path, "0009")
    written = first.stat().st_mtime_ns

    assert _snapshot_before_upgrade(path, "0009") == first
    assert first.stat().st_mtime_ns == written


def test_admin_commands_do_not_upgrade_the_schema(db, capsys):
    _at(db, "0009")
    before = db.read_bytes()

    assert cli.main(["list"]) == 1

    err = capsys.readouterr().err
    assert "0009" in err and "devicehub-admin migrate" in err and "restart" in err
    assert db.read_bytes() == before
    assert current_revision(db) == "0009"


def test_migrate_upgrades_with_the_server_stopped_only(db, capsys):
    _at(db, "0009")
    lock = dblock.acquire(db.resolve())
    try:
        assert cli.main(["migrate"]) == 1
    finally:
        dblock.release(lock)
    assert "running" in capsys.readouterr().err
    assert current_revision(db) == "0009"

    assert cli.main(["migrate"]) == 0

    out = capsys.readouterr().out
    assert "from 0009 to" in out and "before-upgrade-0009" in out
    assert current_revision(db) == head_revision()
    assert cli.main(["list"]) == 0
    assert cli.main(["migrate"]) == 0
    assert "already" in capsys.readouterr().out


def test_a_first_device_can_be_added_before_the_server_ever_ran(db):
    args = [
        "add-device",
        "PC",
        "--type",
        "desktop",
        "--location",
        "home",
        "--lan-ip",
        "192.168.0.10",
    ]
    assert cli.main(args) == 0
    assert current_revision(db) == head_revision()
    assert list(db.parent.glob("*before-upgrade*")) == []


def test_a_database_newer_than_the_code_is_refused(db, capsys):
    run_migrations(_url(db))
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE alembic_version SET version_num = '0099'")
        conn.commit()

    assert cli.main(["list"]) == 1
    assert "does not know" in capsys.readouterr().err


# ---------- DEVICEHUB_DB_PATH through a symbolic link ----------


def _link_or_skip(link, target) -> None:
    """A symbolic link to a file; skipped where none can be made (Windows
    without developer mode or the privilege). CI on Linux always runs it."""
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a symbolic link here: {exc}")


def test_a_link_and_its_target_take_the_same_lock(tmp_path):
    real = tmp_path / "real" / "devicehub.db"
    real.parent.mkdir()
    real.touch()
    link = tmp_path / "linked" / "devicehub.db"
    _link_or_skip(link, real)

    held = dblock.acquire(link)
    try:
        with pytest.raises(dblock.DatabaseInUse):
            dblock.acquire(real)
    finally:
        dblock.release(held)


def test_restore_is_refused_while_the_server_runs_through_a_link(db, tmp_path, capsys):
    run_migrations(_url(db))  # DEVICEHUB_DB_PATH of the CLI: the real file
    link = tmp_path / "linked" / "devicehub.db"
    _link_or_skip(link, db)
    backup = tmp_path / "devicehub-20261114-0330.db"
    run_migrations(_url(backup))

    with TestClient(create_app(make_settings(tmp_path, db_path=link))):
        assert cli.main(["restore", str(backup)]) == 1

    assert "server is running" in capsys.readouterr().err


# ---------- older before-restore copies are pruned ----------


def _fake_set(db, stamp: str, *suffixes: str) -> list:
    paths = [db.with_name(f"devicehub.db.before-restore-{stamp}{s}") for s in ("", *suffixes)]
    for path in paths:
        path.write_bytes(b"old copy")
    return paths


def _before_restore_names(db) -> list[str]:
    return sorted(p.name for p in db.parent.glob("devicehub.db.before-restore-*"))


def test_restore_keeps_only_the_newest_two_before_restore_sets(db, tmp_path, capsys):
    run_migrations(_url(db))
    oldest = _fake_set(db, "20200101-000000")
    older = _fake_set(db, "20200102-000000", "-wal", "-shm")
    newer = _fake_set(db, "20200103-000000")
    unrelated = db.with_name("devicehub.db.before-restore-notes.txt")
    unrelated.write_text("mine")
    backup = tmp_path / "devicehub-20261114-0330.db"
    run_migrations(_url(backup))

    assert cli.main(["restore", str(backup)]) == 0

    out = capsys.readouterr().out
    for path in [*oldest, *older]:
        assert not path.exists()
        assert path.name in out
    assert "removed older copies" in out
    assert newer[0].exists() and unrelated.exists()
    names = _before_restore_names(db)
    written = [n for n in names if not n.startswith("devicehub.db.before-restore-2020")]
    # The one just written (one file) and the newest older one, plus the stray file.
    assert len(written) == 2 and unrelated.name in written
    assert newer[0].name in names


def test_restore_never_prunes_the_file_it_restored_from(db, tmp_path, capsys):
    run_migrations(_url(db))
    source = db.with_name("devicehub.db.before-restore-20200101-000000")
    run_migrations(_url(source))
    middle = _fake_set(db, "20200102-000000")
    newest = _fake_set(db, "20200103-000000")

    assert cli.main(["restore", str(source)]) == 0

    assert source.exists()
    assert not middle[0].exists()
    assert newest[0].exists()
    assert len(_before_restore_names(db)) == 3


def test_restore_never_prunes_the_copy_it_just_wrote(db, tmp_path, capsys):
    # A clock set back: the copy just written sorts as the oldest.
    run_migrations(_url(db))
    future = [_fake_set(db, "29990101-000000")[0], _fake_set(db, "29990102-000000")[0]]
    backup = tmp_path / "devicehub-20261114-0330.db"
    run_migrations(_url(backup))

    assert cli.main(["restore", str(backup)]) == 0

    assert "removed older copies" not in capsys.readouterr().out
    assert all(path.exists() for path in future)
    assert len(_before_restore_names(db)) == 3


def test_a_failure_to_prune_does_not_fail_the_restore(db, tmp_path, capsys, monkeypatch):
    run_migrations(_url(db))
    backup = tmp_path / "devicehub-20261114-0330.db"
    run_migrations(_url(backup))

    def broken(*_args):
        raise PermissionError("in use")

    monkeypatch.setattr(cli, "_prune_before_restore", broken)
    assert cli.main(["restore", str(backup)]) == 0
    assert "could not remove older before-restore files" in capsys.readouterr().out
