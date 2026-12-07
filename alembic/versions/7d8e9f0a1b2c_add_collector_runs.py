"""Add collector_runs: the history of collector executions (Issue #571)."""

import sqlalchemy as sa
from alembic import op

revision = "7d8e9f0a1b2c"
down_revision = "6c7d8e9f0a1b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "collector_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("vcenter_id", sa.Uuid(), nullable=False),
        sa.Column("collector_id", sa.String(64), nullable=False),
        sa.Column("collector_version", sa.String(64), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("events_inserted", sa.Integer(), nullable=False),
        sa.Column("metrics_inserted", sa.Integer(), nullable=False),
        sa.Column("logs_inserted", sa.Integer(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("error_type", sa.String(128), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_collector_runs"),
        sa.ForeignKeyConstraint(
            ["vcenter_id"], ["vcenters.id"], ondelete="CASCADE", name="fk_collector_runs_vcenter_id"
        ),
        sa.CheckConstraint("status IN ('ok', 'failed')", name="ck_collector_runs_status"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_collector_runs_vcenter_collector_started",
        "collector_runs",
        ["vcenter_id", "collector_id", "started_at"],
        if_not_exists=True,
    )
    op.create_index("ix_collector_runs_started_at", "collector_runs", ["started_at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_collector_runs_started_at", table_name="collector_runs", if_exists=True)
    op.drop_index("ix_collector_runs_vcenter_collector_started", table_name="collector_runs", if_exists=True)
    op.drop_table("collector_runs", if_exists=True)
