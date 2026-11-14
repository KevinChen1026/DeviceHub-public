"""Telling a Tailscale address from a LAN one.

`devicehub-admin set-device --address` takes either, and the dashboard shows
them separately, so the address goes to `tailscale_address` or `lan_ip`
depending on what it is.
"""

import ipaddress

# Tailscale assigns IPv4 from the CGNAT range and IPv6 from its own ULA prefix.
TAILSCALE_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)


def is_tailscale_address(address: str) -> bool:
    """True for a tailnet IP or a MagicDNS name (`host.tailnet.ts.net` or a bare `host`)."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        name = address.rstrip(".").lower()
        # A bare host name only resolves through MagicDNS on the Pi.
        return name.endswith(".ts.net") or "." not in name
    return any(ip in network for network in TAILSCALE_NETWORKS)
