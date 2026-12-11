"""発火時の材料の行に、作った時点のルールの種類と作成の時刻を写す（Issue #577 の PR E1c のレビュー）。

Revision ID: a577f1b2c3d4
Revises: a577e1b2c3d4

SQLite の ``alert_rules`` は ``sqlite_autoincrement`` ではなく、消したルールの ID を新しいルールが使い回すことが
ある。材料の行の ``rule_id`` には外部キーが無いので、使い回した ID のルールの種類で集め、上限に消したルールの行を
数えていた。

``alert_rules`` を ``sqlite_autoincrement`` で作り直す案は採らない。起動時の移行は ``PRAGMA foreign_keys=ON`` の接続で
流れ、``DROP TABLE alert_rules`` の暗黙の DELETE が ``ON DELETE CASCADE`` で通知の状態・通知履歴（とそこから配信待ち
の通知）を消すため（``e8f9a0b1c2d3`` の注記と同じ事情）。

- ``rule_type``: 行を作った時点のルールの種類。ジョブはルールの表を引かずに、これを読む。
- ``rule_created_at``: 行を作った時点のルールの作成の時刻。上限は ``rule_id`` とこの時刻の組で数える。
- 既にある行は、今のルールから埋める（今のルールが消えていれば NULL）。時刻は UTC の tz 付きの値にそろえて書き、
  アプリ（``UtcAwareDateTime``）が書く値と同じ形にする（上限の比べ方が文字列の一致になる SQLite のため）。
- ``op.add_column`` だけで、表は作り直さない。

ID は連番の形に従わない（Issue 番号を先頭に入れた）。
"""

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "a577f1b2c3d4"
down_revision = "a577e1b2c3d4"
branch_labels = None
depends_on = None

_TABLE = "alert_evidence_captures"


def upgrade() -> None:
    bind = op.get_bind()
    # stamp のやり直しで移行が再実行されても、足した列は残す。
    existing = {column["name"] for column in sa.inspect(bind).get_columns(_TABLE)}
    if "rule_type" not in existing:
        op.add_column(_TABLE, sa.Column("rule_type", sa.String(64), nullable=True))
    if "rule_created_at" not in existing:
        op.add_column(_TABLE, sa.Column("rule_created_at", sa.DateTime(timezone=True), nullable=True))

    rules = sa.table(
        "alert_rules", sa.column("id", sa.Integer()), sa.column("rule_type", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    captures = sa.table(
        _TABLE, sa.column("id", sa.Uuid()), sa.column("rule_id", sa.Integer()),
        sa.column("rule_type", sa.String()), sa.column("rule_created_at", sa.DateTime(timezone=True)),
    )
    found = bind.execute(
        sa.select(captures.c.id, rules.c.rule_type, rules.c.created_at)
        .join(rules, rules.c.id == captures.c.rule_id)
        .where(captures.c.rule_type.is_(None))
    ).all()
    for capture_id, rule_type, created_at in found:
        bind.execute(
            captures.update().where(captures.c.id == capture_id)
            .values(rule_type=rule_type, rule_created_at=_utc(created_at))
        )


def _utc(value: datetime | None) -> datetime | None:
    """SQLite が返す tz の無い値は UTC とみなす（``UtcAwareDateTime`` の読み方と同じ）。"""
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def downgrade() -> None:
    op.drop_column(_TABLE, "rule_created_at")
    op.drop_column(_TABLE, "rule_type")
