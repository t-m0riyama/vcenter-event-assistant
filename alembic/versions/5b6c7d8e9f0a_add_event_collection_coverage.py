"""Add event collection spans and hourly event coverage (Issue #443)."""

import sqlalchemy as sa
from alembic import op

revision = "5b6c7d8e9f0a"
down_revision = "4a5b6c7d8e9f"
branch_labels = None
depends_on = None


def _vcenter_fk() -> sa.ForeignKey:
    return sa.ForeignKey("vcenters.id", ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "event_collection_spans",
        sa.Column("vcenter_id", sa.Uuid(), _vcenter_fk(), primary_key=True),
        sa.Column("collector_id", sa.String(64), primary_key=True),
        sa.Column("span_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("span_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_end", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "hourly_event_coverage",
        sa.Column("vcenter_id", sa.Uuid(), _vcenter_fk(), primary_key=True),
        sa.Column("collector_id", sa.String(64), primary_key=True),
        sa.Column("hour_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("complete", sa.Boolean(), nullable=False),
        if_not_exists=True,
    )
    op.create_index(
        "ix_hourly_event_coverage_hour", "hourly_event_coverage", ["hour_start"], if_not_exists=True
    )


def downgrade() -> None:
    op.drop_index("ix_hourly_event_coverage_hour", table_name="hourly_event_coverage", if_exists=True)
    op.drop_table("hourly_event_coverage", if_exists=True)
    op.drop_table("event_collection_spans", if_exists=True)
