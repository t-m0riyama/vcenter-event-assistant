"""収集の状態の表に、LUN とパスのジョブの paths_* の列を足す（Issue #562 の PR E2a）。

Revision ID: h562a1b2c3d4
Revises: g562a1b2c3d4

``paths_full_read_at`` は、ホストごとの最後の full の時刻（JSON、``{host_moid: ISO 8601}``）。
ばたつきの列（``paths_flap_state``）は E3 で足す。案 C では ``paths_unmapped`` は要らない（計画書 2.5）。
"""

import sqlalchemy as sa
from alembic import op

revision = "h562a1b2c3d4"
down_revision = "g562a1b2c3d4"
branch_labels = None
depends_on = None

_STATES = "inventory_storage_sync_states"
_COLUMNS = (
    ("paths_instance_uuid", sa.String(256)),
    ("paths_first_success_at", sa.DateTime(timezone=True)),
    ("paths_last_started_at", sa.DateTime(timezone=True)),
    ("paths_last_success_at", sa.DateTime(timezone=True)),
    ("paths_last_failure_at", sa.DateTime(timezone=True)),
    ("paths_last_error", sa.Text()),
    ("paths_last_warning", sa.Text()),
    ("paths_last_warning_at", sa.DateTime(timezone=True)),
    ("paths_object_count", sa.Integer()),
    ("paths_full_read_at", sa.JSON()),
)


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_STATES)}
    # stamp のやり直しで移行が再実行されても、足した列は残す。
    with op.batch_alter_table(_STATES) as batch:
        for name, kind in _COLUMNS:
            if name not in existing:
                batch.add_column(sa.Column(name, kind))


def downgrade() -> None:
    with op.batch_alter_table(_STATES) as batch:
        for name, _ in reversed(_COLUMNS):
            batch.drop_column(name)
