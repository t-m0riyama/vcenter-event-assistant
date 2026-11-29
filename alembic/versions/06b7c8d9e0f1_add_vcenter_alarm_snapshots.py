"""Add authoritative current alarm snapshots and collection leases."""

import sqlalchemy as sa
from alembic import op

revision = "06b7c8d9e0f1"
down_revision = "f5a6b7c8d9e0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vcenter_alarm_snapshots",
        sa.Column(
            "vcenter_id",
            sa.Uuid(),
            sa.ForeignKey("vcenters.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("attempt_id", sa.Uuid()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("last_failure_at", sa.DateTime(timezone=True)),
        sa.Column("instance_uuid", sa.String(256)),
        sa.Column("snapshot_id", sa.Uuid()),
        sa.Column("items", sa.JSON(), nullable=False),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("vcenter_alarm_snapshots", if_exists=True)
