"""Administration commands: devices and API tokens.

uv run devicehub-admin add-device KEVIN-LAPTOP --type laptop --location remote
uv run devicehub-admin set-device KEVIN-DESKTOP --lan-ip 192.168.1.20 --probe-port 22
uv run devicehub-admin set-device KEVIN-LAPTOP --tailscale kevin-laptop.tail1234.ts.net

The dashboard's 設定 page does the same; this is for scripts and recovery.
uv run devicehub-admin issue-token KEVIN-LAPTOP
uv run devicehub-admin list
uv run devicehub-admin revoke-token dh_AbCdEfG   (a prefix from `list`, or the whole token)

Put a backup back (plan 11.5). Stop the server first:
uv run devicehub-admin restore server/data/backups/devicehub-20261114-0330.db

These commands never upgrade the database schema; the server does that when
it starts. To upgrade without starting it (server stopped):
uv run devicehub-admin migrate
"""

import argparse
import os
import re
import shutil
import socket
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from alembic.script import ScriptDirectory
from pydantic import ValidationError
from sqlalchemy import exc as sa_exc
from sqlalchemy import select

from app.api.settings import _FIELD_LABEL as FIELD_LABELS
from app.config import Settings
from app.core import dblock
from app.core.audit import CLI_ACTOR, record
from app.core.auth import TOKEN_PREFIX_LENGTH, agent_refusal, hash_token, new_agent_token
from app.core.backup import integrity_problem
from app.core.monitor import probe_target
from app.core.names import clashing_name
from app.core.timeutil import utcnow
from app.database import (
    BEFORE_RESTORE,
    BEFORE_UPGRADE,
    RESTORING,
    alembic_config,
    copy_database,
    current_revision,
    fsync_dir,
    fsync_file,
    has_tables,
    head_revision,
    interrupted_restore,
    interrupted_restore_message,
    make_engine,
    make_session_factory,
    remove_database_file,
    run_migrations,
)
from app.models import (
    AUDIT_DEVICE_ADDED,
    AUDIT_DEVICE_UPDATED,
    AUDIT_TOKEN_ISSUED,
    AUDIT_TOKEN_REVOKED,
    DEVICE_TYPES,
    NETWORK_LOCATIONS,
    POWER_CONTROLS,
    ApiToken,
    Device,
)
from app.schemas.settings import DeviceSettingsIn, name_key

# Sets of <database>.before-restore-<time> files kept; older ones are deleted
# after a restore, like before-upgrade copies (database.BEFORE_UPGRADE_KEEP).
BEFORE_RESTORE_KEEP = 2


def _fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def _local_time(value: datetime) -> str:
    """Times are stored in UTC (plan 9.0); show them in the machine's local timezone."""
    return value.astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


def _validated(fields: dict) -> DeviceSettingsIn | None:
    """The same input model and rules the settings page uses; errors printed."""
    try:
        return DeviceSettingsIn(**fields)
    except ValidationError as exc:
        print("error: the device settings are not valid, nothing changed:", file=sys.stderr)
        for problem in exc.errors():
            field = ".".join(str(part) for part in problem["loc"])
            message = problem["msg"].removeprefix("Value error, ")
            print(f"  {field + ': ' if field else ''}{message}", file=sys.stderr)
        return None


def _address_fields(args) -> dict:
    # Each address goes exactly where the user put it. An empty value or
    # port 0 clears the field.
    fields = {}
    if args.lan_ip is not None:
        fields["lan_ip"] = args.lan_ip
    if args.tailscale is not None:
        fields["tailscale_address"] = args.tailscale
    if args.probe_port is not None:
        fields["probe_port"] = args.probe_port or None
    if args.power_control is not None:
        fields["power_control"] = args.power_control
    if args.ssh_user is not None:
        fields["ssh_user"] = args.ssh_user
    return fields


def _apply(device: Device, data: DeviceSettingsIn) -> None:
    for field, value in data.model_dump().items():
        setattr(device, field, value)


def add_device(session, args) -> int:
    if args.location is None:
        # Where the device is decides which address gets probed: never guessed.
        return _fail("pass --location home (same LAN as the Pi) or --location remote")
    data = _validated(
        {
            "name": args.name,
            "device_type": args.type,
            "network_location": args.location,
            **_address_fields(args),
        }
    )
    if data is None:
        return 1
    other = clashing_name(session, data.name)
    if other is not None:
        return _fail(f"device {other!r} already exists (names are compared ignoring case)")
    device = Device()
    _apply(device, data)
    session.add(device)
    where = f"{data.device_type}, {data.network_location}"
    record(session, CLI_ACTOR, AUDIT_DEVICE_ADDED, data.name, where)
    session.commit()
    print(f"added device {data.name!r} ({where}), {_probe_summary(device)}")
    return 0


class _NoSuchDevice(Exception):
    """The message says why no single device was found."""

    def __init__(self, message: str, missing: bool) -> None:
        super().__init__(message)
        self.missing = missing  # False: more than one matched


def _find_device(session, name: str) -> Device:
    """The device called `name`, ignoring case as names are compared everywhere
    (core/names.py). An exact match wins over rows that clash from before that
    rule; two or more that differ only in case are not guessed between."""
    exact = session.scalar(select(Device).where(Device.name == name))
    if exact is not None:
        return exact
    key = name_key(name)
    found = [
        device
        for device in session.scalars(select(Device).order_by(Device.id))
        if name_key(device.name) == key
    ]
    if not found:
        raise _NoSuchDevice(f"device {name!r} not found", missing=True)
    if len(found) > 1:
        names = ", ".join(repr(device.name) for device in found)
        raise _NoSuchDevice(
            f"{len(found)} devices match {name!r} ignoring case ({names}); give the exact name",
            missing=False,
        )
    return found[0]


def set_device(session, args) -> int:
    try:
        device = _find_device(session, args.name)
    except _NoSuchDevice as exc:
        return _fail(str(exc))
    options = (
        args.location,
        args.lan_ip,
        args.tailscale,
        args.probe_port,
        args.power_control,
        args.ssh_user,
    )
    if all(option is None for option in options):
        return _fail(
            "nothing to change; pass --location, --lan-ip, --tailscale, --probe-port, "
            "--power-control or --ssh-user"
        )
    # The merged result is what gets validated: what the device has now plus
    # the given flags, as the settings page's full-form PUT would send it.
    fields = {field: getattr(device, field) for field in DeviceSettingsIn.model_fields}
    if args.location is not None:
        fields["network_location"] = args.location
    fields.update(_address_fields(args))
    data = _validated(fields)
    if data is None:
        return 1
    # Field names only, as the settings page records them; values never go
    # into the audit trail.
    changed = [
        FIELD_LABELS[field]
        for field, value in data.model_dump().items()
        if getattr(device, field) != value
    ]
    if not changed:
        print(f"nothing to change for {device.name!r}: it already has those settings")
        return 0
    _apply(device, data)
    record(session, CLI_ACTOR, AUDIT_DEVICE_UPDATED, device.name, "、".join(changed))
    session.commit()
    print(f"updated {device.name!r} ({device.network_location}): {_probe_summary(device)}")
    return 0


def _probe_summary(device: Device) -> str:
    target = probe_target(device)
    return f"probe {target}" if target else "no reachability probe"


def _port(value: str) -> int:
    port = int(value)
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 0 and 65535")
    return port


def _add_address_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--location",
        choices=NETWORK_LOCATIONS,
        help="home: same LAN as the Pi, probed on --lan-ip; remote: Tailscale only",
    )
    parser.add_argument("--lan-ip", help="LAN IP address (empty to clear)")
    parser.add_argument("--tailscale", help="Tailscale IP or MagicDNS name (empty to clear)")
    parser.add_argument(
        "--probe-port",
        type=_port,
        help="TCP port to probe, e.g. 22 for sshd or 5000 for DSM (0 to clear)",
    )
    parser.add_argument(
        "--power-control",
        choices=POWER_CONTROLS,
        help="ssh: sleep and shut down over SSH to powerctl (needs --ssh-user); none: off",
    )
    parser.add_argument(
        "--ssh-user", help="account on the device for SSH power control (empty to clear)"
    )


def issue_token(session, args) -> int:
    try:
        device = _find_device(session, args.device)
    except _NoSuchDevice as exc:
        return _fail(f"{exc}; run add-device first" if exc.missing else str(exc))
    refusal = agent_refusal(device)
    if refusal is not None:
        return _fail(f"no agent token for {device.name!r}: {refusal}")
    row, token = new_agent_token(device)
    session.add(row)
    record(session, CLI_ACTOR, AUDIT_TOKEN_ISSUED, device.name, f"{row.token_prefix}…")
    session.commit()
    print(f"agent token for {device.name!r} (shown once, store it in the agent's .env):")
    print(token)
    return 0


MIN_PREFIX_LENGTH = 6  # "dh_" plus three characters; an empty prefix matches everything


def revoke_token(session, args) -> int:
    # `list` prints prefixes followed by "...": accept them pasted back as they are.
    given = args.prefix.strip().rstrip(".…").strip()
    if len(given) < MIN_PREFIX_LENGTH:
        return _fail(f"give at least {MIN_PREFIX_LENGTH} characters of the token prefix (see list)")
    active = ApiToken.revoked_at.is_(None)
    if len(given) > TOKEN_PREFIX_LENGTH:
        # Longer than any stored prefix: the whole token, matched by its hash.
        # It is a secret, so no message repeats more of it than a prefix.
        shown = f"{given[:TOKEN_PREFIX_LENGTH]}..."
        matches = session.scalars(
            select(ApiToken).where(ApiToken.token_hash == hash_token(given), active)
        ).all()
        if not matches:
            return _fail(
                f"no active token is the one given ({shown}); give the whole token, "
                f"or its prefix as `list` shows it"
            )
    else:
        matches = session.scalars(
            select(ApiToken)
            .where(ApiToken.token_prefix.startswith(given, autoescape=True), active)
            .order_by(ApiToken.id)
        ).all()
        if not matches:
            return _fail(f"no active token starts with {given!r}")
    prefix = given[:TOKEN_PREFIX_LENGTH]
    if len(matches) > 1:
        print(
            f"error: {len(matches)} tokens start with {prefix!r}, nothing revoked:", file=sys.stderr
        )
        for token in matches:
            print(f"  {token.token_prefix}...  {token.name}", file=sys.stderr)
        return 1
    matches[0].revoked_at = utcnow()
    device = session.get(Device, matches[0].device_id) if matches[0].device_id else None
    subject = device.name if device else matches[0].name
    record(session, CLI_ACTOR, AUDIT_TOKEN_REVOKED, subject, f"{matches[0].token_prefix}…")
    session.commit()
    print(f"revoked {matches[0].name} ({matches[0].token_prefix}...)")
    return 0


def list_all(session, _args) -> int:
    devices = session.scalars(select(Device).order_by(Device.name)).all()
    print("Devices:")
    for device in devices:
        flag = "" if device.enabled else " [disabled]"
        probe = _probe_summary(device)
        kind = f"{device.device_type}, {device.network_location}"
        print(f"  {device.id:>3}  {device.name}  ({kind}){flag}  {probe}")
    if not devices:
        print("  (none)")

    tokens = session.scalars(select(ApiToken).order_by(ApiToken.id)).all()
    print("Tokens:")
    for token in tokens:
        state = "revoked" if token.revoked_at else "active"
        used = _local_time(token.last_used_at) if token.last_used_at else "never"
        print(f"  {token.token_prefix}...  {token.name}  {state}  last used: {used}")
    if not tokens:
        print("  (none)")
    return 0


def _server_answers(settings: Settings) -> bool:
    host = "127.0.0.1" if settings.host in ("0.0.0.0", "::") else settings.host
    try:
        with socket.create_connection((host, settings.port), timeout=2):
            return True
    except OSError:
        return False


def _looks_like_devicehub(path: Path) -> bool:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'devices'"
        ).fetchone()
    return row is not None


def _move(source: Path, target: Path) -> None:
    """os.replace, retried briefly on Windows sharing violations.

    Windows Defender or the search indexer can hold a just-written database
    file open for a moment, and renaming it then fails with WinError 32. That
    never happens on the Pi; on Windows a short retry rides it out.
    """
    for attempt in range(20):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if sys.platform != "win32" or attempt == 19:
                raise
            time.sleep(0.25)


def _sibling(db_path: Path, suffix: str) -> Path:
    return db_path.with_name(db_path.name + suffix)


class _Refused(Exception):
    """Stop with this message; nothing has changed."""


def _take_lock(settings: Settings, what: str):
    """The database lock, for work that must not run beside a server.

    Two checks:
    1. The lock the server holds on <database>.lock while it runs. It follows
       the database file itself, whatever address the server listens on, and
       the system releases it when the server dies, so it is never stale.
       Holding it here also keeps a server from starting halfway through.
    2. A connection attempt to DEVICEHUB_HOST:PORT, for a server that does not
       take the lock: one from before 0.5.0 that was updated on disk but not
       restarted yet.
    """
    try:
        lock = dblock.acquire(settings.db_path)
    except dblock.DatabaseInUse:
        raise _Refused(f"the DeviceHub server is running on this database; {what}") from None
    if _server_answers(settings):
        dblock.release(lock)
        raise _Refused(
            f"something is listening on {settings.host}:{settings.port}; "
            "stop the DeviceHub server first (sudo systemctl stop devicehub-api)"
        )
    return lock


def _keep_current(db_path: Path) -> list[str]:
    """Copy the database about to be replaced to <database>.before-restore-<time>.

    Normally one self-contained file: everything in the -wal is checkpointed
    into the database first and the copy is made with the backup API, so it
    can be restored on its own later. A database SQLite cannot read (often
    the reason for a restore) is kept byte for byte instead, with its -wal
    and -shm under matching names. Either way the database itself stays in
    place until the restored one replaces it in a single rename.
    """
    if not db_path.exists():
        return []
    aside = _free_before_restore_name(db_path)
    tmp = aside.with_name(aside.name + ".tmp")
    remove_database_file(tmp)
    try:
        with closing(sqlite3.connect(db_path)) as live:
            busy = live.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            if busy:
                raise _Refused("another program is using the database; close it and try again")
            copy_database(live, tmp)
        _move(tmp, aside)
        return [aside.name]
    except sqlite3.OperationalError as exc:
        # Disk full, I/O error, locked: not a damaged database.
        raise _Refused(
            f"could not copy the current database aside, nothing changed: {exc}"
        ) from exc
    except sqlite3.DatabaseError as exc:
        print(f"warning: the current database cannot be read ({exc}); keeping its files as is")
    finally:
        remove_database_file(tmp)
    kept = []
    for suffix in ("", "-wal", "-shm"):
        old = _sibling(db_path, suffix)
        if old.exists():
            target = aside.with_name(aside.name + suffix)
            _copy_private(old, target)
            fsync_file(target)
            kept.append(target.name)
    return kept


def _copy_private(source: Path, target: Path) -> None:
    """shutil.copyfile, but readable by the owner only from the start, like
    every other copy of the database (it holds token hashes)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    with source.open("rb") as src, os.fdopen(os.open(target, flags, 0o600), "wb") as dst:
        shutil.copyfileobj(src, dst)
    try:
        os.chmod(target, 0o600)  # a file that was already there keeps its mode otherwise
    except OSError:
        pass  # Windows takes no POSIX modes


# <database>.before-restore-<time>[-<n>][-wal|-shm]: a second restore within
# the same second gets "-2", and so on, instead of overwriting the first copy.
def _before_restore_pattern(db_path: Path) -> re.Pattern[str]:
    return re.compile(
        re.escape(db_path.name + BEFORE_RESTORE) + r"(\d{8}-\d{6})(?:-(\d+))?(-wal|-shm)?"
    )


def _free_before_restore_name(db_path: Path) -> Path:
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    serial = 1
    while True:
        name = db_path.name + BEFORE_RESTORE + stamp + ("" if serial == 1 else f"-{serial}")
        aside = db_path.with_name(name)
        if not any(_sibling(aside, s).exists() for s in ("", "-wal", "-shm", ".tmp")):
            return aside
        serial += 1


def _before_restore_sets(db_path: Path) -> dict[tuple[str, int], list[Path]]:
    """<database>.before-restore-<time> files by (<time>, serial); a set is the
    file plus the -wal and -shm kept beside it when it was copied byte for byte."""
    pattern = _before_restore_pattern(db_path)
    sets: dict[tuple[str, int], list[Path]] = {}
    for path in db_path.parent.glob(db_path.name + BEFORE_RESTORE + "*"):
        match = pattern.fullmatch(path.name)
        if match and path.is_file():
            key = (match.group(1), int(match.group(2) or 1))
            sets.setdefault(key, []).append(path)
    return sets


def _prune_before_restore(db_path: Path, protected: set[Path]) -> list[str]:
    """Delete all but the newest BEFORE_RESTORE_KEEP sets. Returns the names removed.

    Newest by the time (and serial) in the name. A set holding a protected
    file (the one just written, the backup just restored from) is never deleted.
    """
    sets = _before_restore_sets(db_path)
    removed = []
    for stamp in sorted(sets, reverse=True)[BEFORE_RESTORE_KEEP:]:
        files = sets[stamp]
        if any(path.resolve() in protected for path in files):
            continue
        for path in sorted(files):
            path.unlink(missing_ok=True)
            removed.append(path.name)
    if removed:
        fsync_dir(db_path.parent)
    return removed


def _swap_in(incoming: Path, db_path: Path) -> list[str]:
    kept = _keep_current(db_path)
    # Whatever was in the -wal is in the database (and in the copy above) now.
    # Left beside the restored file, SQLite would replay it into the wrong
    # database, so it goes before the swap.
    for suffix in ("-wal", "-shm"):
        _sibling(db_path, suffix).unlink(missing_ok=True)
    # The only step that touches the live name: an interruption leaves either
    # the old database or the restored one there, never neither.
    _move(incoming, db_path)
    fsync_dir(db_path.parent)
    return kept


def restore(settings: Settings, args) -> int:
    """Replace the database with a backup. The current one is kept under a new name."""
    backup = Path(args.file).resolve()
    db_path = settings.db_path.resolve()
    incoming = _sibling(db_path, RESTORING)
    if not backup.is_file():
        return _fail(f"backup file {backup} not found")
    if backup == db_path:
        return _fail("that is the live database, not a backup")
    if backup == incoming:
        return _fail(
            f"{incoming.name} is the unfinished copy of an interrupted restore; "
            "restore the backup file it came from instead"
        )

    try:
        lock = _take_lock(settings, "stop it first (sudo systemctl stop devicehub-api)")
    except _Refused as exc:
        return _fail(str(exc))
    leftover = incoming.exists()
    try:
        # Read-only. A backup with a -wal still beside it (a before-restore
        # file from an older version, a copy of a live database) is checked
        # and copied together with what is in that -wal.
        problem = integrity_problem(backup)
        if problem is not None:
            return _fail(f"{backup.name} failed the integrity check, nothing changed: {problem}")
        db_path.parent.mkdir(parents=True, exist_ok=True)
        remove_database_file(incoming)
        with closing(sqlite3.connect(f"{backup.as_uri()}?mode=ro", uri=True)) as source:
            copy_database(source, incoming)
        # Checked again as it will be used: the copy, not the source.
        problem = integrity_problem(incoming)
        if problem is not None:
            return _fail(f"the copy of {backup.name} failed the integrity check: {problem}")
        if not _looks_like_devicehub(incoming):
            return _fail(f"{backup.name} is not a DeviceHub database, nothing changed")
        revision = current_revision(incoming)
        if revision is not None and not _known_revision(revision):
            # The server could not start on it: it cannot upgrade, or go back
            # from, a schema it does not know.
            return _fail(
                f"{backup.name} has database schema {revision}, which this version of "
                f"DeviceHub does not know (it expects {head_revision()}); it was made by a "
                "newer version, nothing changed. Update this checkout first (git pull, uv sync)."
            )
        kept = _swap_in(incoming, db_path)
        # The restore is done; a failure to tidy up does not undo it.
        try:
            protected = {backup, *(db_path.parent / name for name in kept)}
            pruned = _prune_before_restore(db_path, {p.resolve() for p in protected})
        except OSError as exc:
            pruned = []
            print(f"warning: could not remove older {BEFORE_RESTORE.strip('.-')} files: {exc}")
    except _Refused as exc:
        return _fail(str(exc))
    except (OSError, sqlite3.Error) as exc:
        return _fail(f"restore failed: {exc}")
    finally:
        remove_database_file(incoming)
        dblock.release(lock)

    if leftover:
        print(f"removed {incoming.name}, left by an earlier restore that did not finish")
    print(f"checked {backup.name}: integrity ok")
    if kept:
        print(f"kept the previous database in {db_path.parent} as: {', '.join(kept)}")
    else:
        print("there was no previous database")
    if pruned:
        print(
            f"removed older copies (only the newest {BEFORE_RESTORE_KEEP} are kept): "
            f"{', '.join(pruned)}"
        )
    print(f"restored {backup} -> {db_path}")
    print("start the server now (sudo systemctl start devicehub-api); it brings an older")
    print("backup up to the current schema on startup.")
    return 0


def migrate(settings: Settings, _args) -> int:
    """Upgrade the schema with the server stopped (the server does it itself on start)."""
    db_path = settings.db_path.resolve()
    try:
        lock = _take_lock(
            settings,
            "it upgrades the schema itself when it starts: sudo systemctl restart devicehub-api",
        )
    except _Refused as exc:
        return _fail(str(exc))
    try:
        leftovers = interrupted_restore(db_path)
        if leftovers:
            return _fail(interrupted_restore_message(db_path, leftovers))
        try:
            before, head = current_revision(db_path), head_revision()
        except (sqlite3.DatabaseError, sa_exc.DatabaseError) as exc:
            return _fail(f"{db_path} is not a readable database, nothing changed: {exc}")
        if before == head:
            print(f"the schema is already at {head}")
            return 0
        try:
            run_migrations(settings.database_url)
        except Exception as exc:
            try:
                now = current_revision(db_path)
            except (sqlite3.DatabaseError, sa_exc.DatabaseError):
                now = None
            return _fail(f"upgrade failed, the schema is still at {now or 'nothing'}: {exc}")
    finally:
        dblock.release(lock)
    if before is None:
        print(f"created a new database at {head}: {db_path}")
    else:
        print(f"upgraded the schema from {before} to {head}")
        print(f"the database as it was is in {_sibling(db_path, BEFORE_UPGRADE + before)}")
    return 0


def _known_revision(revision: str) -> bool:
    """Whether this version of DeviceHub has the schema revision (so it can
    upgrade from it). One made by a newer version is not known."""
    try:
        known = ScriptDirectory.from_config(alembic_config("sqlite://")).get_revision(revision)
    except Exception:
        known = None
    return known is not None


def _schema_problem(settings: Settings) -> str | None:
    """Why the other commands cannot use the database, or None when they can.

    They never upgrade an existing database: run between `git pull` and the
    restart, that would change the schema under the old server still running.
    A database that does not exist yet is created, so the first device can be
    added before the server ever ran.
    """
    # The real file, as the server and `restore` see it (core/dblock.py).
    db_path = settings.db_path.resolve()
    leftovers = interrupted_restore(db_path)
    if leftovers:
        return interrupted_restore_message(db_path, leftovers)
    try:
        tables = has_tables(db_path)
        revision = current_revision(db_path) if tables else None
    except (sqlite3.DatabaseError, sa_exc.DatabaseError) as exc:
        return f"{db_path} is not a readable database (damaged?); restore a backup: {exc}"
    if not tables:
        try:
            lock = dblock.acquire(db_path)
        except dblock.DatabaseInUse:
            return "the DeviceHub server is creating the database right now; try again in a moment"
        try:
            run_migrations(settings.database_url)
        finally:
            dblock.release(lock)
        return None
    head = head_revision()
    if revision == head:
        return None
    if revision is None:
        return f"{db_path} has no schema version; it is not a DeviceHub database"
    if not _known_revision(revision):
        return (
            f"the database schema is at {revision}, which this version of DeviceHub does not "
            f"know (it expects {head}); update this checkout (git pull, uv sync)"
        )
    return (
        f"the database schema is at {revision}, this version of DeviceHub needs {head}. "
        "Restart the server to upgrade it (sudo systemctl restart devicehub-api), "
        "or stop the server and run `devicehub-admin migrate`."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="devicehub-admin", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add-device", help="register a device")
    p.add_argument("name")
    p.add_argument("--type", required=True, choices=DEVICE_TYPES)
    _add_address_options(p)
    p.set_defaults(func=add_device)

    p = sub.add_parser("set-device", help="change how a device is probed")
    p.add_argument("name")
    _add_address_options(p)
    p.set_defaults(func=set_device)

    p = sub.add_parser("issue-token", help="issue an agent token for a device")
    p.add_argument("device")
    p.set_defaults(func=issue_token)

    p = sub.add_parser("revoke-token", help="revoke a token by its prefix")
    p.add_argument("prefix")
    p.set_defaults(func=revoke_token)

    p = sub.add_parser("list", help="list devices and tokens")
    p.set_defaults(func=list_all)

    p = sub.add_parser("restore", help="replace the database with a backup (server stopped)")
    p.add_argument("file", help="a devicehub-YYYYMMDD-HHMM.db backup file")
    p.set_defaults(func=restore)

    p = sub.add_parser("migrate", help="upgrade the database schema (server stopped)")
    p.set_defaults(func=migrate)

    args = parser.parse_args(argv)
    settings = Settings()
    if args.command in ("restore", "migrate"):
        # Before anything else opens the database.
        return args.func(settings, args)
    problem = _schema_problem(settings)
    if problem is not None:
        return _fail(problem)
    engine = make_engine(settings.database_url)
    try:
        with make_session_factory(engine)() as session:
            return args.func(session, args)
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
