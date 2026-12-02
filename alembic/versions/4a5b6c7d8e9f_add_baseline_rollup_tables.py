"""Add baseline rollup tables (hourly metric / event / log counts, coverage, dirty marks, state)."""

import sqlalchemy as sa
from alembic import op

revision = "4a5b6c7d8e9f"
down_revision = "39e0f1a2b3c4"
branch_labels = None
depends_on = None


def _vcenter_fk() -> sa.ForeignKey:
    return sa.ForeignKey("vcenters.id", ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "metric_series",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("vcenter_id", sa.Uuid(), _vcenter_fk(), nullable=False),
        sa.Column("entity_moid", sa.String(256), nullable=False),
        sa.Column("metric_key", sa.String(256), nullable=False),
        sa.Column("entity_type", sa.String(128), nullable=False),
        sa.Column("entity_name", sa.String(1024), nullable=False),
        sa.Column("name_hour", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("vcenter_id", "entity_moid", "metric_key", name="uq_metric_series_key"),
        if_not_exists=True,
    )
    op.create_table(
        "hourly_metric_stats",
        sa.Column(
            "series_id",
            sa.Integer(),
            sa.ForeignKey("metric_series.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("hour_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("sample_count", sa.Integer(), nullable=False),
        sa.Column("value_sum", sa.Float(), nullable=False),
        sa.Column("value_min", sa.Float(), nullable=False),
        sa.Column("value_max", sa.Float(), nullable=False),
        if_not_exists=True,
    )
    op.create_index(
        "ix_hourly_metric_stats_hour", "hourly_metric_stats", ["hour_start"], if_not_exists=True
    )
    op.create_table(
        "hourly_event_counts",
        sa.Column("vcenter_id", sa.Uuid(), _vcenter_fk(), primary_key=True),
        sa.Column("hour_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("event_type", sa.String(512), primary_key=True),
        sa.Column("event_count", sa.Integer(), nullable=False),
        if_not_exists=True,
    )
    op.create_index(
        "ix_hourly_event_counts_hour", "hourly_event_counts", ["hour_start"], if_not_exists=True
    )
    op.create_table(
        "hourly_log_counts",
        sa.Column("vcenter_id", sa.Uuid(), _vcenter_fk(), primary_key=True),
        sa.Column("hour_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("host", sa.String(512), primary_key=True),
        sa.Column("log_count", sa.Integer(), nullable=False),
        sa.Column("warning_count", sa.Integer(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False),
        if_not_exists=True,
    )
    op.create_index(
        "ix_hourly_log_counts_hour", "hourly_log_counts", ["hour_start"], if_not_exists=True
    )
    op.create_table(
        "hourly_coverage",
        sa.Column("vcenter_id", sa.Uuid(), _vcenter_fk(), primary_key=True),
        sa.Column("hour_start", sa.DateTime(timezone=True), primary_key=True),
        if_not_exists=True,
    )
    op.create_index(
        "ix_hourly_coverage_hour", "hourly_coverage", ["hour_start"], if_not_exists=True
    )
    op.create_table(
        "baseline_dirty_hours",
        sa.Column("vcenter_id", sa.Uuid(), _vcenter_fk(), primary_key=True),
        sa.Column("source", sa.String(16), primary_key=True),
        sa.Column("hour_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("marked_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "baseline_rollup_state",
        sa.Column("id", sa.SmallInteger(), primary_key=True, autoincrement=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("baseline_rollup_state", if_exists=True)
    op.drop_table("baseline_dirty_hours", if_exists=True)
    op.drop_index("ix_hourly_coverage_hour", table_name="hourly_coverage", if_exists=True)
    op.drop_table("hourly_coverage", if_exists=True)
    op.drop_index("ix_hourly_log_counts_hour", table_name="hourly_log_counts", if_exists=True)
    op.drop_table("hourly_log_counts", if_exists=True)
    op.drop_index("ix_hourly_event_counts_hour", table_name="hourly_event_counts", if_exists=True)
    op.drop_table("hourly_event_counts", if_exists=True)
    op.drop_index("ix_hourly_metric_stats_hour", table_name="hourly_metric_stats", if_exists=True)
    op.drop_table("hourly_metric_stats", if_exists=True)
    op.drop_table("metric_series", if_exists=True)
