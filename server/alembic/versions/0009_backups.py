"""backups: the result of every database backup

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
    op.create_table(
        "backups",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("requested_by", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("file_name", sa.String(64)),
        sa.Column("size_bytes", sa.Integer),
        sa.Column("copy_status", sa.String(16), nullable=False),
        sa.Column("error_message", sa.String(500)),
    )
    op.create_index("ix_backups_started", "backups", ["started_at"])


def downgrade() -> None:
    op.drop_index("ix_backups_started", table_name="backups")
    op.drop_table("backups")
