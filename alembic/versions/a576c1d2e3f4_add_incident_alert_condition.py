"""インシデントの通知の写しに、条件と段の列を足す（Issue #576 の PR B1c）。

Revision ID: a576c1d2e3f4
Revises: a576b1c2d3e4

``incident_alerts`` の ``condition``（イベントの種別か条件の ID）と ``stage``（段）。長さは ``alert_history`` と同じ。
過去の写しは埋めない（NULL は「列を足す前の写しか、対象を列に持たない種類の通知」）。

``op.add_column`` だけで、表は作り直さない。ID は連番の形に従わない（Issue 番号を先頭に入れた）。
"""

import sqlalchemy as sa
from alembic import op

revision = "a576c1d2e3f4"
down_revision = "a576b1c2d3e4"
branch_labels = None
depends_on = None

_TABLE = "incident_alerts"


def _columns() -> list[sa.Column]:
    return [
        sa.Column("condition", sa.String(512), nullable=True),
        sa.Column("stage", sa.String(32), nullable=True),
    ]


def _existing() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、足した列は残す。
    existing = _existing()
    for column in _columns():
        if column.name not in existing:
            op.add_column(_TABLE, column)


def downgrade() -> None:
    # ALTER TABLE ... DROP COLUMN（SQLite は 3.35 以降）で、表を作り直さずに消す。
    existing = _existing()
    for column in reversed(_columns()):
        if column.name in existing:
            op.drop_column(_TABLE, column.name)
