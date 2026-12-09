"""アラートの状態に、通知した時点のメンバーの列を追加する（Issue #573 の PR F2）。

Revision ID: a573a1b2c3d4
Revises: f562a1b2c3d4

ID は連番の形に従わない（Issue 番号を先頭に入れた）。親を付け替えるときは ``down_revision`` の 1 行だけを
変える。既存の行は NULL のままにし、評価は NULL を「列を足す前の状態」として読む。
"""

import sqlalchemy as sa
from alembic import op

revision = "a573a1b2c3d4"
down_revision = "f562a1b2c3d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("alert_states") as batch:
        batch.add_column(sa.Column("notified_members", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("alert_states") as batch:
        batch.drop_column("notified_members")
