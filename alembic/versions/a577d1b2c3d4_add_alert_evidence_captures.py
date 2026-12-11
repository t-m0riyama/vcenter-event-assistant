"""発火時の材料の表を追加する（Issue #577 の PR D）。

Revision ID: a577d1b2c3d4
Revises: a555c1b2c3d4

- ``alert_evidence_captures``: 自動のスナップショット 1 行に最大 1 行。スナップショットが消えると CASCADE で消え、
  通知履歴が消えると ``alert_history_id`` が NULL になる（材料とインシデントとの紐付けは残す）。
- ``op.create_table`` だけで、既存の表は変えない（SQLite で表を作り直すと、``incident_snapshots`` の紐付けが
  CASCADE で消えるおそれがあるため。計画書 4.1）。既存のルールには行が無いのが正常である。

ID は連番の形に従わない（Issue 番号を先頭に入れた）。親を付け替えるときは ``down_revision`` の 1 行と、
``tests/test_db_session_migrations.py`` の ``test_alert_evidence_captures_migration_round_trip`` の ``before`` を変える。
"""

import sqlalchemy as sa
from alembic import op

revision = "a577d1b2c3d4"
down_revision = "a555c1b2c3d4"
branch_labels = None
depends_on = None

_TABLE = "alert_evidence_captures"
_STATUS = "capture_status IN ('pending', 'partial', 'complete', 'failed', 'skipped')"


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、作った表と索引は残す。
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "snapshot_id",
            sa.Uuid(),
            sa.ForeignKey("incident_timeline_manual_snapshots.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("alert_history_id", sa.Integer(), sa.ForeignKey("alert_history.id", ondelete="SET NULL")),
        sa.Column("rule_id", sa.Integer(), nullable=False),
        sa.Column("context_key", sa.String(512), nullable=False),
        sa.Column("capture_status", sa.String(16), nullable=False),
        sa.Column("fired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("capture_due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("capture_attempts", sa.Integer(), nullable=False),
        sa.Column("capture_error", sa.String(500)),
        sa.Column("evidence_payload", sa.JSON()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("snapshot_id", name="uq_alert_evidence_captures_snapshot_id"),
        sa.CheckConstraint(_STATUS, name="ck_alert_evidence_captures_status"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_alert_evidence_captures_alert_history_id", _TABLE, ["alert_history_id"], if_not_exists=True,
    )
    op.create_index(
        "ix_alert_evidence_captures_rule_key_created",
        _TABLE,
        ["rule_id", "context_key", "created_at"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_alert_evidence_captures_status_due", _TABLE, ["capture_status", "capture_due_at"], if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
