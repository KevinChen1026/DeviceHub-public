"""Move LAN addresses out of tailscale_address

Before this revision `devicehub-admin set-device --address` stored every
address in `tailscale_address`, LAN IPs included. Addresses that are not
Tailscale ones move to `lan_ip` (when that is empty), so the dashboard shows
them under the right label. Probing is unchanged: it falls back to `lan_ip`.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-14
"""

import ipaddress
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of app.core.addresses.is_tailscale_address as of this revision.
_TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def _is_tailscale(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        name = address.rstrip(".").lower()
        return name.endswith(".ts.net") or "." not in name
    return any(ip in network for network in _TAILNET)


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, tailscale_address FROM devices "
            "WHERE tailscale_address IS NOT NULL AND lan_ip IS NULL"
        )
    ).all()
    for device_id, address in rows:
        if not _is_tailscale(address):
            conn.execute(
                sa.text(
                    "UPDATE devices SET lan_ip = :address, tailscale_address = NULL WHERE id = :id"
                ),
                {"address": address, "id": device_id},
            )


def downgrade() -> None:
    # Nothing to undo: both columns existed before, and the old code read
    # whichever was set.
    pass
