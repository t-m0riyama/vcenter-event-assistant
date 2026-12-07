"""イベントの引数と fault の型を保存する列を足す（Issue #570）。

列を足すだけにする。SQLite で events を作り直す（batch_alter_table）と、
event_entities の行が CASCADE で消える（e8f9a0b1c2d3 の説明を参照）。既存の行は NULL のまま。
"""

import sqlalchemy as sa
from alembic import op

revision = "6c7d8e9f0a1b"
down_revision = "5b6c7d8e9f0a"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("arguments", sa.JSON()),
    ("arguments_truncated", sa.Boolean()),
    ("fault_type", sa.String(256)),
)


def _existing() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("events")}


def upgrade() -> None:
    existing = _existing()
    for name, column_type in _COLUMNS:
        if name not in existing:
            op.add_column("events", sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    existing = _existing()
    for name, _ in reversed(_COLUMNS):
        if name in existing:
            op.drop_column("events", name)
