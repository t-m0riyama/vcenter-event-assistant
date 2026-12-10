"""障害パターンの検知の記録の表と、記録のジョブのカーソルの表を追加する（Issue #574 の PR A）。

Revision ID: a574a1b2c3d4
Revises: a573a1b2c3d4

- ``event_pattern_detection_records``: 検知かまとまりの 1 回分。vCenter を消すと消える。
- ``event_pattern_record_cursors``: vCenter ごとの処理済みの ``events.id`` の最大と、記録を始めた時刻。

どちらも ``create_table`` だけで、既存の表は変えない。ID は連番の形に従わない（Issue 番号を先頭に入れた）。
親を付け替えるときは ``down_revision`` の 1 行だけを変える。
"""

import sqlalchemy as sa
from alembic import op

revision = "a574a1b2c3d4"
down_revision = "a573a1b2c3d4"
branch_labels = None
depends_on = None

_RECORDS = "event_pattern_detection_records"
_CURSORS = "event_pattern_record_cursors"


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _vcenter_fk() -> sa.ForeignKey:
    return sa.ForeignKey("vcenters.id", ondelete="CASCADE")


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、作った表は残す。
    if not _has_table(_RECORDS):
        op.create_table(
            _RECORDS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("vcenter_id", sa.Uuid(), _vcenter_fk(), nullable=False),
            sa.Column("pattern_id", sa.String(64), nullable=False),
            sa.Column("unit_kind", sa.String(16), nullable=False),
            sa.Column("subject_key", sa.String(256), nullable=False),
            sa.Column("device_key", sa.String(256), nullable=False, server_default=""),
            sa.Column("entity_type", sa.String(64), nullable=True),
            sa.Column("name_snapshot", sa.String(512), nullable=True),
            sa.Column("first_utc", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_utc", sa.DateTime(timezone=True), nullable=False),
            sa.Column("event_count", sa.Integer(), nullable=False),
            sa.Column("max_event_id", sa.Integer(), nullable=False),
            sa.Column("samples", sa.JSON(), nullable=False),
            sa.Column("member_moids", sa.JSON(), nullable=True),
            sa.Column("member_overflow", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("members", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "vcenter_id", "pattern_id", "unit_kind", "subject_key", "device_key", "first_utc",
                name="uq_event_pattern_detection_records_key_first",
            ),
        )
        op.create_index(
            "ix_event_pattern_detection_records_subject", _RECORDS, ["vcenter_id", "subject_key", "last_utc"],
        )
        op.create_index("ix_event_pattern_detection_records_pattern", _RECORDS, ["pattern_id", "last_utc"])
        op.create_index("ix_event_pattern_detection_records_last_utc", _RECORDS, ["last_utc"])
    if not _has_table(_CURSORS):
        op.create_table(
            _CURSORS,
            sa.Column("vcenter_id", sa.Uuid(), _vcenter_fk(), primary_key=True),
            sa.Column("last_event_id", sa.Integer(), nullable=False),
            sa.Column("recorded_since", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    if _has_table(_CURSORS):
        op.drop_table(_CURSORS)
    if _has_table(_RECORDS):
        op.drop_table(_RECORDS)
