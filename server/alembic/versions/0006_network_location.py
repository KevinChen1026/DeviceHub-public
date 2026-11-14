"""devices.network_location: home (same LAN as the Pi) or remote (Tailscale only)

The user states where a device is; which address the server probes follows
from that instead of being guessed from the address itself. Existing laptops
start as remote and everything else as home; both can be changed later.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("devices") as batch:
        batch.add_column(
            sa.Column("network_location", sa.String(16), nullable=False, server_default="home")
        )
    op.execute("UPDATE devices SET network_location = 'remote' WHERE device_type = 'laptop'")


def downgrade() -> None:
    with op.batch_alter_table("devices") as batch:
        batch.drop_column("network_location")
