"""ストレージの状態のジョブの収集の状態の表を追加する（Issue #562 の PR E1）。

Revision ID: e562a1b2c3d4
Revises: d548a1b2c3d4

ID は連番の形に従わない（Issue 番号を先頭に入れた）。
今の値と変化は Issue #564 の表（``inventory_entity_states``・``inventory_entity_state_changes``）に
書くので、この表は収集の状態だけを持つ。後続の PR C・E2 は、同じ表に自分の列を足す。
"""

import sqlalchemy as sa
from alembic import op

revision = "e562a1b2c3d4"
down_revision = "d548a1b2c3d4"
branch_labels = None
depends_on = None

_TABLE = "inventory_storage_sync_states"


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、作成済みの表は残す。
    op.create_table(
        _TABLE,
        sa.Column(
            "vcenter_id",
            sa.Uuid,
            sa.ForeignKey("vcenters.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("mount_instance_uuid", sa.String(256)),
        sa.Column("mount_first_success_at", sa.DateTime(timezone=True)),
        sa.Column("mount_last_started_at", sa.DateTime(timezone=True)),
        sa.Column("mount_last_success_at", sa.DateTime(timezone=True)),
        sa.Column("mount_last_failure_at", sa.DateTime(timezone=True)),
        sa.Column("mount_last_error", sa.Text),
        sa.Column("mount_last_warning", sa.Text),
        sa.Column("mount_last_warning_at", sa.DateTime(timezone=True)),
        sa.Column("mount_object_count", sa.Integer),
        sa.Column("mount_empty_held", sa.Boolean, nullable=False, server_default=sa.false()),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
