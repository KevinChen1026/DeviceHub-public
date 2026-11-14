"""metrics: raw per-minute metrics (wide rows)

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "metrics",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "device_id",
            sa.Integer,
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sample_count", sa.Integer, nullable=False),
        sa.Column("cpu_percent", sa.Float),
        sa.Column("ram_used_bytes", sa.BigInteger),
        sa.Column("ram_total_bytes", sa.BigInteger),
        sa.Column("net_rx_bps", sa.Float),
        sa.Column("net_tx_bps", sa.Float),
        sa.Column("extra", sa.JSON),
    )
    op.create_index("ix_metrics_device_collected", "metrics", ["device_id", "collected_at"])


def downgrade() -> None:
    op.drop_index("ix_metrics_device_collected", table_name="metrics")
    op.drop_table("metrics")
