"""Periodic reachability checks and status evaluation (plan 2.2, 5.3).

Windows blocks ICMP by default, so reachability is a TCP connect to a port the
device is known to serve (sshd on the desktop, DSM on the NAS), as power_bot does.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import datetime

from sqlalchemy import select

from app.core.auth import takes_agent
from app.core.state import MonitoredDevice
from app.core.timeutil import utcnow
from app.models import LOCATION_REMOTE, Device

log = logging.getLogger(__name__)

Probe = Callable[[str, int, float], Awaitable[bool]]


async def tcp_probe(host: str, port: int, timeout: float) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, TimeoutError):
        return False
    writer.close()
    with suppress(OSError):
        await writer.wait_closed()
    return True


def probe_host(device: Device) -> str | None:
    """Where to probe a device, or None when it has no usable target.

    The user says where the device is (network_location); the address follows
    from that, never from what the address looks like. A home device is probed
    on its LAN IP, a remote one over Tailscale. Home devices registered before
    the location existed may only have a Tailscale address: that still works.
    """
    # The server does not probe itself: that it runs is the evidence (plan 10.2).
    if device.is_server or not device.probe_port:
        return None
    if device.network_location == LOCATION_REMOTE:
        return device.tailscale_address or None
    return device.lan_ip or device.tailscale_address or None


def host_port(host: str, port: int) -> str:
    """`host:port` as shown to the user; an IPv6 address goes in brackets
    (`[fe80::1]:22`), since its own colons would run into the port's."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def probe_target(device: Device) -> str | None:
    host = probe_host(device)
    return host_port(host, device.probe_port) if host else None


def expects_agent(device: Device) -> bool:
    """Whether reports are expected: from an agent, or from the server about itself."""
    return device.is_server or takes_agent(device)


def _devices(session_factory) -> tuple[list[Device], list[int]]:
    """Enabled devices, and the ids of disabled ones."""
    with session_factory() as session:
        devices = session.scalars(select(Device)).all()
        enabled = [device for device in devices if device.enabled]
        return enabled, [device.id for device in devices if not device.enabled]


async def run_checks(state, probe: Probe = tcp_probe, now: datetime | None = None) -> int:
    """Probe every enabled device once and re-evaluate. Returns status changes.

    Disabled devices are not probed; their status is moved to unknown once.
    A device enabled, disabled or changed while this runs is left to the next
    tick: what was read about it is out of date.
    """
    settings = state.settings
    # Before reading: a change committed after this point shows up as a new mark.
    switches = state.store.switch_marks()
    devices, disabled = await asyncio.to_thread(_devices, state.session_factory)

    async def check(device: Device) -> MonitoredDevice:
        host = probe_host(device)
        reachable = None
        if host:
            reachable = await probe(host, device.probe_port, settings.probe_timeout_s)
        return MonitoredDevice(device.id, expects_agent(device), reachable)

    results = await asyncio.gather(*(check(device) for device in devices))
    now = now or utcnow()
    changes = state.store.mark_disabled(disabled, now, switches)
    changes += state.store.apply_checks(
        results, now, settings.agent_timeout_s, settings.offline_after_failures, switches
    )
    if changes:
        # Transitions are written right away instead of waiting for the batch (plan 4.4).
        await asyncio.to_thread(state.store.flush, state.session_factory)
    return changes


async def monitor_loop(state) -> None:
    while True:
        try:
            await run_checks(state)
        except Exception:
            log.exception("monitor tick failed")
        await asyncio.sleep(state.settings.probe_interval_s)
