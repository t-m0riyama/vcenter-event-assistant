"""アラートの状態と通知履歴に、対象と通知の規則の列を足す（Issue #576 の PR B1a）。

Revision ID: a576b1c2d3e4
Revises: a577f1b2c3d4

列の意味は ``docs/plans/2026-12-22-alert-conditions-and-webhook.md`` の 2.2 と 2.6。

- 両方の表の ``vcenter_id``・``entity_moid``・``entity_name``・``condition``・``stage``: 通知の対象と条件。
  ``vcenter_id`` に外部キーは付けない（vCenter を消しても履歴を残す）。
- ``alert_states`` の ``last_judged_at``・``candidate_since``・``open_targets``・``notify_seq``。
- ``alert_history`` の ``registered_at``・``notify_reason``。

過去の行は埋めない（NULL は「列を足す前の行か、対象を列に持たない種類」）。``notify_seq`` だけは NULL を許さず 0 で始める。

``op.add_column`` だけで、表は作り直さない。``alert_history`` を作り直すと、外部キーの検査が有効な接続では
``DROP TABLE`` の暗黙の DELETE で配信待ち（``alert_notification_outbox``）が CASCADE で消える。

ID は連番の形に従わない（Issue 番号を先頭に入れた）。
"""

import sqlalchemy as sa
from alembic import op

revision = "a576b1c2d3e4"
down_revision = "a577f1b2c3d4"
branch_labels = None
depends_on = None


def _target_columns() -> list[sa.Column]:
    return [
        sa.Column("vcenter_id", sa.Uuid(), nullable=True),
        sa.Column("entity_moid", sa.String(256), nullable=True),
        sa.Column("entity_name", sa.String(1024), nullable=True),
        sa.Column("condition", sa.String(512), nullable=True),
        sa.Column("stage", sa.String(32), nullable=True),
    ]


def _columns() -> dict[str, list[sa.Column]]:
    return {
        "alert_states": [
            *_target_columns(),
            sa.Column("last_judged_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("candidate_since", sa.DateTime(timezone=True), nullable=True),
            sa.Column("open_targets", sa.JSON(), nullable=True),
            sa.Column("notify_seq", sa.Integer(), nullable=False, server_default="0"),
        ],
        "alert_history": [
            *_target_columns(),
            sa.Column("registered_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("notify_reason", sa.String(32), nullable=True),
        ],
    }


_INDEXES = (
    ("ix_alert_states_vcenter_id_entity_moid", "alert_states", ["vcenter_id", "entity_moid"]),
    ("ix_alert_history_vcenter_id_entity_moid", "alert_history", ["vcenter_id", "entity_moid"]),
    ("ix_alert_history_rule_id_registered_at", "alert_history", ["rule_id", "registered_at"]),
)


def _existing_columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _existing_indexes(table: str) -> set[str | None]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、足した列と索引は残す。
    for table, columns in _columns().items():
        existing = _existing_columns(table)
        for column in columns:
            if column.name not in existing:
                op.add_column(table, column)
    for name, table, names in _INDEXES:
        if name not in _existing_indexes(table):
            op.create_index(name, table, names)


def downgrade() -> None:
    # SQLite は索引に使われている列を消せないので、索引を先に消す。列は ALTER TABLE ... DROP COLUMN（3.35 以降）で、
    # 表を作り直さずに消す。
    for name, table, _ in _INDEXES:
        if name in _existing_indexes(table):
            op.drop_index(name, table_name=table)
    for table, columns in _columns().items():
        existing = _existing_columns(table)
        for column in reversed(columns):
            if column.name in existing:
                op.drop_column(table, column.name)
