"""devices.is_server, and the two metrics only the server reports

The server collects metrics about the machine it runs on (plan 10.2). At most
one device may be flagged; the partial unique index holds that even if the API
check is bypassed.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Plain ADD COLUMN: no table rebuild needed for a column with a default.
    op.add_column(
        "devices",
        sa.Column("is_server", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "ux_devices_single_server",
        "devices",
        ["is_server"],
        unique=True,
        sqlite_where=sa.text("is_server = 1"),
    )
    op.add_column("metrics", sa.Column("cpu_temp_c", sa.Float))
    op.add_column("metrics", sa.Column("disk_write_bps", sa.Float))


def downgrade() -> None:
    op.drop_index("ux_devices_single_server", table_name="devices")
    with op.batch_alter_table("devices") as batch:
        batch.drop_column("is_server")
    with op.batch_alter_table("metrics") as batch:
        batch.drop_column("disk_write_bps")
        batch.drop_column("cpu_temp_c")
    # Rollups named cpu_temp / disk_write would be unknown to the old code.
    op.execute("DELETE FROM metrics_rollup WHERE metric_name IN ('cpu_temp', 'disk_write')")
