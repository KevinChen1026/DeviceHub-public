"""Administration commands: devices and API tokens.

uv run devicehub-admin add-device KEVIN-LAPTOP --type laptop
uv run devicehub-admin set-device KEVIN-DESKTOP --address 192.168.1.20 --probe-port 22
uv run devicehub-admin issue-token KEVIN-LAPTOP
uv run devicehub-admin list
uv run devicehub-admin revoke-token dh_AbCdEfG
"""

import argparse
import sys
from datetime import datetime

from sqlalchemy import select

from app.config import Settings
from app.core.addresses import is_tailscale_address
from app.core.auth import TOKEN_PREFIX_LENGTH, generate_token, hash_token
from app.core.monitor import probe_host
from app.core.timeutil import utcnow
from app.database import make_engine, make_session_factory, run_migrations
from app.models import TOKEN_TYPE_AGENT, ApiToken, Device

DEVICE_TYPES = ("desktop", "laptop", "nas", "raspberry_pi")


def _fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def _local_time(value: datetime) -> str:
    """Times are stored in UTC (plan 9.0); show them in the machine's local timezone."""
    return value.astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


def add_device(session, args) -> int:
    if session.scalar(select(Device).where(Device.name == args.name)):
        return _fail(f"device {args.name!r} already exists")
    device = Device(name=args.name, device_type=args.type)
    _apply_probe_options(device, args)
    session.add(device)
    session.commit()
    print(f"added device {args.name!r} ({args.type}), {_probe_summary(device)}")
    return 0


def set_device(session, args) -> int:
    device = session.scalar(select(Device).where(Device.name == args.name))
    if device is None:
        return _fail(f"device {args.name!r} not found")
    if args.address is None and args.probe_port is None:
        return _fail("nothing to change; pass --address and/or --probe-port")
    _apply_probe_options(device, args)
    session.commit()
    print(f"updated {device.name!r}: {_probe_summary(device)}")
    return 0


def _apply_probe_options(device: Device, args) -> None:
    # An empty address or port 0 clears the value, which turns the probe off.
    if args.address is not None:
        # The given address becomes the one probed: probe_host() prefers the
        # Tailscale address, so setting one clears the other.
        address = args.address or None
        tailnet = address is not None and is_tailscale_address(address)
        device.tailscale_address = address if tailnet else None
        device.lan_ip = None if tailnet else address
    if args.probe_port is not None:
        device.probe_port = args.probe_port or None


def _probe_summary(device: Device) -> str:
    host = probe_host(device)
    if not host:
        return "no reachability probe"
    kind = "Tailscale" if host == device.tailscale_address else "LAN"
    return f"probe {host}:{device.probe_port} ({kind})"


def _port(value: str) -> int:
    port = int(value)
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 0 and 65535")
    return port


def _add_probe_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--address",
        help=(
            "address the server probes for reachability: a Tailscale IP / MagicDNS name "
            "or a LAN IP, stored as such (empty to clear)"
        ),
    )
    parser.add_argument(
        "--probe-port",
        type=_port,
        help="TCP port to probe, e.g. 22 for sshd or 5000 for DSM (0 to clear)",
    )


def issue_token(session, args) -> int:
    device = session.scalar(select(Device).where(Device.name == args.device))
    if device is None:
        return _fail(f"device {args.device!r} not found; run add-device first")
    token = generate_token()
    session.add(
        ApiToken(
            token_type=TOKEN_TYPE_AGENT,
            device_id=device.id,
            name=f"agent:{device.name}",
            token_hash=hash_token(token),
            token_prefix=token[:TOKEN_PREFIX_LENGTH],
        )
    )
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
    session.commit()
    print(f"revoked {matches[0].name} ({matches[0].token_prefix}...)")
    return 0


def list_all(session, _args) -> int:
    devices = session.scalars(select(Device).order_by(Device.name)).all()
    print("Devices:")
    for device in devices:
        flag = "" if device.enabled else " [disabled]"
        probe = _probe_summary(device)
        print(f"  {device.id:>3}  {device.name}  ({device.device_type}){flag}  {probe}")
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="devicehub-admin", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add-device", help="register a device")
    p.add_argument("name")
    p.add_argument("--type", required=True, choices=DEVICE_TYPES)
    _add_probe_options(p)
    p.set_defaults(func=add_device)

    p = sub.add_parser("set-device", help="change how a device is probed")
    p.add_argument("name")
    _add_probe_options(p)
    p.set_defaults(func=set_device)

    p = sub.add_parser("issue-token", help="issue an agent token for a device")
    p.add_argument("device")
    p.set_defaults(func=issue_token)

    p = sub.add_parser("revoke-token", help="revoke a token by its prefix")
    p.add_argument("prefix")
    p.set_defaults(func=revoke_token)

    p = sub.add_parser("list", help="list devices and tokens")
    p.set_defaults(func=list_all)

    args = parser.parse_args(argv)
    settings = Settings()
    run_migrations(settings.database_url)
    engine = make_engine(settings.database_url)
    try:
        with make_session_factory(engine)() as session:
            return args.func(session, args)
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
