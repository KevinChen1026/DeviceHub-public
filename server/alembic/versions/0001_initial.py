"""initial schema: devices, device_status, api_tokens

Revision ID: 0001
Revises:
Create Date: 2026-11-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ts = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "devices",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(64), nullable=False, unique=True),
        sa.Column("device_type", sa.String(32), nullable=False),
        sa.Column("hostname", sa.String(255)),
        sa.Column("os_name", sa.String(64)),
        sa.Column("os_version", sa.String(128)),
        sa.Column("tailscale_node_id", sa.String(64)),
        sa.Column("tailscale_address", sa.String(255)),
        sa.Column("lan_ip", sa.String(45)),
        sa.Column("mac_address", sa.String(17)),
        sa.Column("wol_broadcast", sa.String(45)),
        sa.Column("wol_enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("probe_port", sa.Integer),
        sa.Column("rdp_port", sa.Integer),
        sa.Column("power_control", sa.String(16), nullable=False, server_default="none"),
        sa.Column("ssh_user", sa.String(64)),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", _ts, nullable=False),
        sa.Column("updated_at", _ts, nullable=False),
    )
    op.create_table(
        "device_status",
        sa.Column(
            "device_id",
            sa.Integer,
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("overall_status", sa.String(16), nullable=False, server_default="unknown"),
        sa.Column("network_status", sa.String(16)),
        sa.Column("agent_status", sa.String(16)),
        sa.Column("service_status", sa.String(16)),
        sa.Column("last_seen_at", _ts),
        sa.Column("last_success_at", _ts),
        sa.Column("last_failure_at", _ts),
        sa.Column("failure_reason", sa.String(255)),
        sa.Column("consecutive_failures", sa.Integer, nullable=False, server_default="0"),
        sa.Column("sleep_notified_at", _ts),
        sa.Column("agent_version", sa.String(32)),
        sa.Column("protocol_version", sa.Integer),
        sa.Column("last_health_check_at", _ts),
        sa.Column("status_message", sa.String(255)),
    )
    op.create_table(
        "api_tokens",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("token_type", sa.String(16), nullable=False),
        sa.Column("device_id", sa.Integer, sa.ForeignKey("devices.id", ondelete="CASCADE")),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("token_prefix", sa.String(16), nullable=False),
        sa.Column("created_at", _ts, nullable=False),
        sa.Column("last_used_at", _ts),
        sa.Column("expires_at", _ts),
        sa.Column("revoked_at", _ts),
    )


def downgrade() -> None:
    op.drop_table("api_tokens")
    op.drop_table("device_status")
    op.drop_table("devices")
