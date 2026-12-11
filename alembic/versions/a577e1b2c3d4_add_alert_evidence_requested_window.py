"""発火時の材料の行に、タイムラインの求めた期間を足す（Issue #577 の PR E1b）。

Revision ID: a577e1b2c3d4
Revises: a577d1b2c3d4

- ``requested_from``・``requested_to``: 2 段目が求めた期間（UTC、NULL 可）。集めた期間はスナップショットの期間の欄に
  あり、行数の上限で狭めたかは、この 2 つとスナップショットの期間の食い違いで決まる（文を解析させない）。2 段目より
  前の行と、2 段目に進まなかった行は NULL。
- ``op.add_column`` だけで、表は作り直さない（SQLite の作り直しで紐付けが消えるおそれを避ける。計画書 4.1）。

ID は連番の形に従わない（Issue 番号を先頭に入れた）。親を付け替えるときは ``down_revision`` の 1 行と、
``tests/test_db_session_migrations.py`` の ``test_alert_evidence_requested_window_migration_round_trip`` の
``before`` を変える。
"""

import sqlalchemy as sa
from alembic import op

revision = "a577e1b2c3d4"
down_revision = "a577d1b2c3d4"
branch_labels = None
depends_on = None

_TABLE = "alert_evidence_captures"
_COLUMNS = ("requested_from", "requested_to")


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、足した列は残す。
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    for name in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column(_TABLE, name)
