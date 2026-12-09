"""通知した時点のメンバーと、通知の対象の表記の列を追加する（Issue #573 の PR F2）。

Revision ID: a573a1b2c3d4
Revises: f562a1b2c3d4

- ``alert_states.notified_members``: 障害パターンのルールで、最後に通知した時点のメンバー（ホストの moid →
  その検知の ``last_utc``）。鍵が入れ替わるときの引き継ぎに使う。
- ``alert_history.resource_label``: 共通の対象の鍵の通知を登録したときの表記（「クラスタ cl01（ホスト 16 台）」）。
  通知履歴・インシデントの写し・タイムライン・概要が、通知した文面と同じ表記を出すために使う。

既存の行はどちらも NULL のままにする（列を足す前の状態・ホストの鍵の通知として読む）。ID は連番の形に従わない
（Issue 番号を先頭に入れた）。親を付け替えるときは ``down_revision`` の 1 行だけを変える。
"""

import sqlalchemy as sa
from alembic import op

revision = "a573a1b2c3d4"
down_revision = "f562a1b2c3d4"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("alert_states", "notified_members", sa.JSON()),
    ("alert_history", "resource_label", sa.Text()),
)


def _existing(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、足した列は残す。
    for table, name, kind in _COLUMNS:
        if name not in _existing(table):
            op.add_column(table, sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    # SQLite でも ALTER TABLE ... DROP COLUMN（3.35 以降）で、表を作り直さずに消す。作り直すと、通知履歴に
    # 紐付く配信待ち（alert_notification_outbox）が外部キーの CASCADE で消える。
    for table, name, _ in reversed(_COLUMNS):
        if name in _existing(table):
            op.drop_column(table, name)
