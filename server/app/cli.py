"""Administration commands: devices and API tokens.

uv run devicehub-admin add-device KEVIN-LAPTOP --type laptop --location remote
uv run devicehub-admin set-device KEVIN-DESKTOP --lan-ip 192.168.1.20 --probe-port 22
uv run devicehub-admin set-device KEVIN-LAPTOP --tailscale kevin-laptop.tail1234.ts.net

The dashboard's 設定 page does the same; this is for scripts and recovery.
uv run devicehub-admin issue-token KEVIN-LAPTOP
uv run devicehub-admin list
uv run devicehub-admin revoke-token dh_AbCdEfG

Put a backup back (plan 11.5). Stop the server first:
uv run devicehub-admin restore server/data/backups/devicehub-20261114-0330.db
"""

import argparse
import os
import shutil
import socket
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from app.config import Settings
from app.core import dblock
from app.core.audit import CLI_ACTOR, record
from app.core.auth import new_agent_token
from app.core.backup import integrity_problem
from app.core.monitor import probe_host
from app.core.timeutil import utcnow
from app.database import make_engine, make_session_factory, run_migrations
from app.models import (
    AUDIT_DEVICE_ADDED,
    AUDIT_DEVICE_UPDATED,
    AUDIT_TOKEN_ISSUED,
    AUDIT_TOKEN_REVOKED,
    DEVICE_TYPES,
    NETWORK_LOCATIONS,
    ApiToken,
    Device,
)


def _fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def _local_time(value: datetime) -> str:
    """Times are stored in UTC (plan 9.0); show them in the machine's local timezone."""
    return value.astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


def add_device(session, args) -> int:
    if session.scalar(select(Device).where(Device.name == args.name)):
        return _fail(f"device {args.name!r} already exists")
    if args.location is None:
        # Where the device is decides which address gets probed: never guessed.
        return _fail("pass --location home (same LAN as the Pi) or --location remote")
    device = Device(name=args.name, device_type=args.type, network_location=args.location)
    _apply_address_options(device, args)
    session.add(device)
    where = f"{args.type}, {device.network_location}"
    record(session, CLI_ACTOR, AUDIT_DEVICE_ADDED, args.name, where)
    session.commit()
    print(f"added device {args.name!r} ({where}), {_probe_summary(device)}")
    return 0


def set_device(session, args) -> int:
    device = session.scalar(select(Device).where(Device.name == args.name))
    if device is None:
        return _fail(f"device {args.name!r} not found")
    options = (args.location, args.lan_ip, args.tailscale, args.probe_port)
    if all(option is None for option in options):
        return _fail("nothing to change; pass --location, --lan-ip, --tailscale or --probe-port")
    if args.location is not None:
        device.network_location = args.location
    _apply_address_options(device, args)
    record(session, CLI_ACTOR, AUDIT_DEVICE_UPDATED, device.name, "位址或探測埠")
    session.commit()
    print(f"updated {device.name!r} ({device.network_location}): {_probe_summary(device)}")
    return 0


def _apply_address_options(device: Device, args) -> None:
    # Each address goes exactly where the user put it. An empty value or
    # port 0 clears the field.
    if args.lan_ip is not None:
        device.lan_ip = args.lan_ip or None
    if args.tailscale is not None:
        device.tailscale_address = args.tailscale or None
    if args.probe_port is not None:
        device.probe_port = args.probe_port or None


def _probe_summary(device: Device) -> str:
    host = probe_host(device)
    return f"probe {host}:{device.probe_port}" if host else "no reachability probe"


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


def issue_token(session, args) -> int:
    device = session.scalar(select(Device).where(Device.name == args.device))
    if device is None:
        return _fail(f"device {args.device!r} not found; run add-device first")
    if device.is_server:
        # Collected by the server process itself (plan 10.2).
        return _fail(f"{device.name!r} is the DeviceHub server itself; it needs no agent token")
    row, token = new_agent_token(device)
    session.add(row)
    record(session, CLI_ACTOR, AUDIT_TOKEN_ISSUED, device.name, f"{row.token_prefix}…")
    session.commit()
    print(f"agent token for {device.name!r} (shown once, store it in the agent's .env):")
    print(token)
    return 0


def revoke_token(session, args) -> int:
    matches = session.scalars(
        select(ApiToken).where(
            ApiToken.token_prefix.startswith(args.prefix, autoescape=True),
            ApiToken.revoked_at.is_(None),
        )
    ).all()
    if not matches:
        return _fail(f"no active token starts with {args.prefix!r}")
    if len(matches) > 1:
        return _fail(f"{len(matches)} tokens start with {args.prefix!r}; use a longer prefix")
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


def restore(settings: Settings, args) -> int:
    """Replace the database with a backup. The current one is kept under a new name."""
    backup = Path(args.file).resolve()
    db_path = settings.db_path.resolve()
    if not backup.is_file():
        return _fail(f"backup file {backup} not found")
    if backup == db_path:
        return _fail("that is the live database, not a backup")

    # Swapping the file under a running server would lose whatever it writes
    # afterwards and can corrupt the restored database, so two checks:
    # 1. The lock the server holds on <database>.lock while it runs. It follows
    #    the database file itself, whatever address the server listens on, and
    #    the system releases it when the server dies, so it is never stale.
    #    Holding it here also keeps a server from starting halfway through.
    # 2. A connection attempt to DEVICEHUB_HOST:PORT, for a server that does not
    #    take the lock: one from before 0.5.0 that was updated on disk but not
    #    restarted yet.
    try:
        lock = dblock.acquire(db_path)
    except dblock.DatabaseInUse:
        return _fail(
            "the DeviceHub server is running on this database; stop it first "
            "(sudo systemctl stop devicehub-api)"
        )
    try:
        if _server_answers(settings):
            return _fail(
                f"something is listening on {settings.host}:{settings.port}; "
                "stop the DeviceHub server first (sudo systemctl stop devicehub-api)"
            )
        problem = integrity_problem(backup)
        if problem is not None:
            return _fail(f"{backup.name} failed the integrity check, nothing changed: {problem}")
        if not _looks_like_devicehub(backup):
            return _fail(f"{backup.name} is not a DeviceHub database, nothing changed")

        db_path.parent.mkdir(parents=True, exist_ok=True)
        # Copy first: if the copy fails (disk full), the current database is untouched.
        incoming = db_path.with_name(db_path.name + ".restoring")
        shutil.copyfile(backup, incoming)
        os.chmod(incoming, 0o600)

        aside = f"{db_path.name}.before-restore-{datetime.now():%Y%m%d-%H%M%S}"
        kept = []
        # The -wal and -shm files belong to the old database. Left behind, SQLite
        # would replay them into the restored one; moved along under matching
        # names, the old database stays complete and can still be opened.
        for suffix in ("", "-wal", "-shm"):
            old = db_path.with_name(db_path.name + suffix)
            if old.exists():
                _move(old, db_path.with_name(aside + suffix))
                kept.append(aside + suffix)
        _move(incoming, db_path)
    finally:
        dblock.release(lock)

    print(f"checked {backup.name}: integrity ok")
    if kept:
        print(f"kept the previous database in {db_path.parent} as: {', '.join(kept)}")
    else:
        print("there was no previous database")
    print(f"restored {backup} -> {db_path}")
    print("start the server now (sudo systemctl start devicehub-api); it brings an older")
    print("backup up to the current schema on startup.")
    return 0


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

    args = parser.parse_args(argv)
    settings = Settings()
    if args.command == "restore":
        # Before anything opens the database or migrates it.
        return restore(settings, args)
    run_migrations(settings.database_url)
    engine = make_engine(settings.database_url)
    try:
        with make_session_factory(engine)() as session:
            return args.func(session, args)
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
