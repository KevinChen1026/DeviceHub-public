"""tasks: remote operations (Wake-on-LAN first) and how they ended

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ts = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "device_id",
            sa.Integer,
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("params", sa.JSON),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("requested_by", sa.String(255), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("requested_at", _ts, nullable=False),
        sa.Column("started_at", _ts),
        sa.Column("deadline_at", _ts),
        sa.Column("completed_at", _ts),
        sa.Column("parent_task_id", sa.Integer, sa.ForeignKey("tasks.id", ondelete="SET NULL")),
        sa.Column("success_reason", sa.String(32)),
        sa.Column("error_code", sa.String(32)),
        sa.Column("result_message", sa.String(255)),
    )
    op.create_index("ix_tasks_device_requested", "tasks", ["device_id", "requested_at"])
    op.create_index("ix_tasks_requested", "tasks", ["requested_at"])


def downgrade() -> None:
    op.drop_index("ix_tasks_requested", table_name="tasks")
    op.drop_index("ix_tasks_device_requested", table_name="tasks")
    op.drop_table("tasks")
