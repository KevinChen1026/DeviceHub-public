"""metrics_rollup: 5-minute and daily aggregates

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "metrics_rollup",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "device_id",
            sa.Integer,
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("bucket", sa.String(4), nullable=False),
        sa.Column("bucket_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metric_name", sa.String(16), nullable=False),
        sa.Column("avg_value", sa.Float, nullable=False),
        sa.Column("min_value", sa.Float, nullable=False),
        sa.Column("max_value", sa.Float, nullable=False),
        sa.Column("sample_count", sa.Integer, nullable=False),
        sa.UniqueConstraint(
            "device_id", "bucket", "metric_name", "bucket_start", name="uq_metrics_rollup"
        ),
    )
    # Retention deletes by bucket and time across all devices.
    op.create_index("ix_metrics_rollup_bucket_start", "metrics_rollup", ["bucket", "bucket_start"])
    op.create_index("ix_metrics_collected", "metrics", ["collected_at"])
    op.create_index("ix_status_history_changed", "status_history", ["changed_at"])


def downgrade() -> None:
    op.drop_index("ix_status_history_changed", table_name="status_history")
    op.drop_index("ix_metrics_collected", table_name="metrics")
    op.drop_index("ix_metrics_rollup_bucket_start", table_name="metrics_rollup")
    op.drop_table("metrics_rollup")
