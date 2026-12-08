"""VM とホストの今の状態・状態の変化・状態の収集の列を追加する（Issue #564）。

Revision ID: a564e1b2c3d4
Revises: c572e1a7d0b4

ID は連番の形に従わない（Issue 番号を先頭に入れた）。
"""

import sqlalchemy as sa
from alembic import op

revision = "a564e1b2c3d4"
down_revision = "c572e1a7d0b4"
branch_labels = None
depends_on = None

_SYNC_TABLE = "inventory_sync_states"
_STATES = "inventory_entity_states"
_CHANGES = "inventory_entity_state_changes"
_SYNC_COLUMNS = {
    "state_instance_uuid": sa.String(256),
    "state_first_success_at": sa.DateTime(timezone=True),
    "state_last_started_at": sa.DateTime(timezone=True),
    "state_last_success_at": sa.DateTime(timezone=True),
    "state_last_failure_at": sa.DateTime(timezone=True),
    "state_last_error": sa.Text(),
    "state_last_warning": sa.Text(),
    "state_last_warning_at": sa.DateTime(timezone=True),
    "state_object_count": sa.Integer(),
}


def _entity_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "vcenter_id",
            sa.Uuid(),
            sa.ForeignKey("vcenters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("moid", sa.String(256), nullable=False),
        sa.Column("entity_type", sa.String(256), nullable=False),
        sa.Column("entity_name", sa.String(1024), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        # NULL だと一意制約が効かないため、要素の無いキーも空文字にする。
        sa.Column("element", sa.String(512), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        _STATES,
        *_entity_columns(),
        sa.Column("format", sa.Integer, nullable=False),
        sa.Column("value", sa.JSON, nullable=False),
        sa.Column("value_hash", sa.String(64), nullable=False),
        sa.Column("truncated", sa.Boolean, nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "vcenter_id", "moid", "key", "element", name="uq_inventory_entity_states_entity"
        ),
        if_not_exists=True,
    )
    op.create_table(
        _CHANGES,
        *_entity_columns(),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("old_value", sa.Text),
        sa.Column("new_value", sa.Text),
        sa.Column("truncated", sa.Boolean, nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True)),
        sa.Column("changed_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "changed_after <= observed_at", name="ck_inventory_entity_state_changes_period"
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ix_inventory_entity_state_changes_entity",
        _CHANGES,
        ["vcenter_id", "moid", "observed_at"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_inventory_entity_state_changes_observed",
        _CHANGES,
        ["observed_at"],
        if_not_exists=True,
    )
    # SQLite で途中から再試行しても、既存の収集状態を保持する。
    existing = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns(_SYNC_TABLE)
    }
    for name, type_ in _SYNC_COLUMNS.items():
        if name not in existing:
            op.add_column(_SYNC_TABLE, sa.Column(name, type_))


def downgrade() -> None:
    for name in reversed(_SYNC_COLUMNS):
        op.drop_column(_SYNC_TABLE, name)
    op.drop_table(_CHANGES)
    op.drop_table(_STATES)
