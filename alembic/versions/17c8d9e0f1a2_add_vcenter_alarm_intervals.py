"""Add vcenter_alarm_intervals (start/end of each triggered alarm)."""

import sqlalchemy as sa
from alembic import op

revision = "17c8d9e0f1a2"
down_revision = "06b7c8d9e0f1"
branch_labels = None
depends_on = None

_TABLE = "vcenter_alarm_intervals"
_INDEXES = {
    "ix_vcenter_alarm_intervals_reopen": [
        "vcenter_id",
        "instance_uuid",
        "alarm_key",
        "ended_at",
    ],
    "ix_vcenter_alarm_intervals_triggered": ["vcenter_id", "triggered_at"],
    "ix_vcenter_alarm_intervals_last_seen": ["vcenter_id", "last_seen_at"],
    "ix_vcenter_alarm_intervals_ended": ["vcenter_id", "ended_at"],
    "ix_vcenter_alarm_intervals_entity": ["vcenter_id", "entity_moid"],
}


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "vcenter_id",
            sa.Uuid(),
            sa.ForeignKey("vcenters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("instance_uuid", sa.String(256), nullable=False),
        sa.Column("alarm_key", sa.String(256), nullable=False),
        sa.Column("alarm_moid", sa.String(256), nullable=False),
        sa.Column("alarm_name", sa.String(1024), nullable=False),
        sa.Column("entity_moid", sa.String(256), nullable=False),
        sa.Column("entity_type", sa.String(256), nullable=False),
        sa.Column("entity_name", sa.String(1024), nullable=False),
        sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_triggered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("end_reason", sa.String(16)),
        sa.Column("gap_count", sa.Integer(), nullable=False),
        sa.Column("max_severity", sa.String(16), nullable=False),
        sa.Column("last_severity", sa.String(16), nullable=False),
        sa.Column("acknowledged", sa.Boolean()),
        if_not_exists=True,
    )
    op.create_index(
        "uq_vcenter_alarm_intervals_open",
        _TABLE,
        ["vcenter_id", "instance_uuid", "alarm_key"],
        unique=True,
        sqlite_where=sa.text("ended_at IS NULL"),
        postgresql_where=sa.text("ended_at IS NULL"),
        if_not_exists=True,
    )
    for name, columns in _INDEXES.items():
        op.create_index(name, _TABLE, columns, if_not_exists=True)


def downgrade() -> None:
    op.drop_table(_TABLE, if_exists=True)
