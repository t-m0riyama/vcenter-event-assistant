"""Add vcenter_task_snapshots (running and queued tasks per vCenter)."""

import sqlalchemy as sa
from alembic import op

revision = "39e0f1a2b3c4"
down_revision = "28d9e0f1a2b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vcenter_task_snapshots",
        sa.Column(
            "vcenter_id",
            sa.Uuid(),
            sa.ForeignKey("vcenters.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("instance_uuid", sa.String(256)),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("last_failure_at", sa.DateTime(timezone=True)),
        sa.Column("snapshot_id", sa.Uuid()),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("dropped_count", sa.Integer(), nullable=False),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("vcenter_task_snapshots", if_exists=True)
