"""通知履歴に、スナップショットと材料を作る番を取った時刻を足す（Issue #576 の PR E1b）。

Revision ID: a576e2b3c4d5
Revises: a576e1b2c3d4

``alert_history.snapshot_claimed_at``。配送が 2 つ以上になっても、履歴 1 行につき 1 回だけ作るための印。
決まりは ``docs/plans/2026-12-22-alert-conditions-and-webhook.md`` の 2.5「履歴のまとめ」。

1 回でも試みた履歴と、終わった履歴には値を入れる（前の版が、初回の配送か登録のときに作り終えている）。NULL のまま残るのは、
まだ試みていない送信待ちの履歴だけ。``op.add_column`` だけで、表は作り直さない（送信待ちが CASCADE で消える）。
"""

import sqlalchemy as sa
from alembic import op

revision = "a576e2b3c4d5"
down_revision = "a576e1b2c3d4"
branch_labels = None
depends_on = None

_TABLE, _COLUMN = "alert_history", "snapshot_claimed_at"


def _has_column() -> bool:
    return _COLUMN in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    # SQLite は、途中で止まると足した列だけが残る。流し直せるよう、列があっても値の無い行を埋める。
    if not _has_column():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.DateTime(timezone=True), nullable=True))
    op.execute(sa.text(f"""
        UPDATE {_TABLE} SET {_COLUMN} = COALESCE(last_attempt_at, notified_at)
        WHERE {_COLUMN} IS NULL
            AND (delivery_status NOT IN ('pending', 'retrying') OR COALESCE(attempt_count, 0) > 0)
    """))


def downgrade() -> None:
    # ALTER TABLE ... DROP COLUMN（SQLite は 3.35 以降）で、表を作り直さずに消す。
    if _has_column():
        op.drop_column(_TABLE, _COLUMN)
