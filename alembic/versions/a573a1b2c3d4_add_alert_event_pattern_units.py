"""障害パターンのルールの単位ごとの通知の状態の表と、通知の対象の表記の列を追加する（Issue #573 の PR F2）。

Revision ID: a573a1b2c3d4
Revises: g553a1b2c3d4

- ``alert_event_pattern_units``: ``grouping: shared`` のルールの、（ルール, パターン, ホスト）ごとの通知の状態。
  ``host`` のルールのホストの鍵の行と同じ列（``state``・``fired_at``・``resolved_at``・``last_notified_at``）と、
  最後に写した ``alert_states`` の鍵（``group_key``）。ルールを消すと消える。
- ``alert_states.resource_label``: まとまりの鍵の行に写した今のメンバーの表記。概要の発火中の行が出す。
- ``alert_history.resource_label``: まとまりの鍵の通知を登録したときの表記（「クラスタ cl01（ホスト 16 台）」）。
  通知履歴・インシデントの写し・タイムラインが、通知した文面と同じ表記を出すために使う。

既存の行の列は NULL のままにする（ホストの鍵の通知として読む）。``host`` のルールから ``shared`` に変えたときの
単位は、評価がホストの鍵の行から起こす。ID は連番の形に従わない（Issue 番号を先頭に入れた）。親を付け替える
ときは ``down_revision`` の 1 行だけを変える。
"""

import sqlalchemy as sa
from alembic import op

revision = "a573a1b2c3d4"
down_revision = "g553a1b2c3d4"
branch_labels = None
depends_on = None

_TABLE = "alert_event_pattern_units"
_COLUMNS = (
    ("alert_states", "resource_label", sa.Text()),
    ("alert_history", "resource_label", sa.Text()),
)


def _existing(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table(_TABLE)


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、作った表と足した列は残す。
    if not _has_table():
        op.create_table(
            _TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "rule_id", sa.Integer(), sa.ForeignKey("alert_rules.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column("context_key", sa.String(512), nullable=False),
            sa.Column("group_key", sa.String(512), nullable=True),
            sa.Column("state", sa.String(32), nullable=False),
            sa.Column("fired_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_notified_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("rule_id", "context_key", name="uq_alert_event_pattern_units_rule_id_context_key"),
        )
    for table, name, kind in _COLUMNS:
        if name not in _existing(table):
            op.add_column(table, sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    # SQLite でも ALTER TABLE ... DROP COLUMN（3.35 以降）で、表を作り直さずに消す。作り直すと、通知履歴に
    # 紐付く配信待ち（alert_notification_outbox）が外部キーの CASCADE で消える。
    for table, name, _ in reversed(_COLUMNS):
        if name in _existing(table):
            op.drop_column(table, name)
    if _has_table():
        op.drop_table(_TABLE)
