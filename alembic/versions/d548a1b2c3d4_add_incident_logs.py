"""インシデントに紐付けたログの写しの表を追加する（Issue #548）。

Revision ID: d548a1b2c3d4
Revises: a564e1b2c3d4

ID は連番の形に従わない（Issue 番号を先頭に入れた）。
元のログの行（``log_records``）と vCenter には外部キーを張らない。ログは保持期間で消え、
vCenter を消しても写しは残すため（``incident_events`` と同じ）。
"""

import sqlalchemy as sa
from alembic import op

revision = "d548a1b2c3d4"
down_revision = "a564e1b2c3d4"
branch_labels = None
depends_on = None

_TABLE = "incident_logs"


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、作成済みの表・索引と写しは残す。
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("incident_id", sa.Uuid, sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("log_id", sa.Integer, nullable=False),
        sa.Column("vcenter_id", sa.Uuid, nullable=False),
        sa.Column("vcenter_name", sa.String(255), nullable=False),
        sa.Column("collector_id", sa.String(64), nullable=False),
        sa.Column("source_id", sa.String(128), nullable=False),
        sa.Column("log_kind", sa.String(64), nullable=False),
        sa.Column("file_generation", sa.String(128), nullable=False),
        sa.Column("byte_offset", sa.BigInteger, nullable=False),
        sa.Column("host", sa.String(512), nullable=False),
        sa.Column("severity", sa.String(64)),
        sa.Column("occurred_at", sa.DateTime(timezone=True)),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("message", sa.Text, nullable=False),
        sa.Column("message_truncated", sa.Boolean, nullable=False),
        sa.Column("added_by", sa.String(256), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "incident_id", "vcenter_id", "collector_id", "source_id", "log_kind", "file_generation", "byte_offset",
            name="uq_incident_logs_source",
        ),
        sqlite_autoincrement=True,
        if_not_exists=True,
    )
    op.create_index("ix_incident_logs_incident_id", _TABLE, ["incident_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table(_TABLE)
