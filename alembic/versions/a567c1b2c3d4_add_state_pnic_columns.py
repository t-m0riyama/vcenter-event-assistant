"""物理 NIC のリンクの記録の成否の列を、inventory_sync_states に足す（Issue #567 の PR C1a）。

Revision ID: a567c1b2c3d4
Revises: a569b1c2d3e4

空の列を足すだけで、既存の行には触れない。戻すと列は消えるが、``host.pnic`` の今の値と変化の行は残る
（前の版はこのキーを読み書きしない）。もう一度上げると列が空なので、次の読み取りで記録をやり直す。
"""

import sqlalchemy as sa
from alembic import op

revision = "a567c1b2c3d4"
down_revision = "a569b1c2d3e4"
branch_labels = None
depends_on = None

_TABLE = "inventory_sync_states"
_COLUMNS = {
    "state_pnic_instance_uuid": sa.String(256),
    "state_pnic_first_success_at": sa.DateTime(timezone=True),
    "state_pnic_last_started_at": sa.DateTime(timezone=True),
    "state_pnic_last_success_at": sa.DateTime(timezone=True),
    "state_pnic_last_failure_at": sa.DateTime(timezone=True),
    "state_pnic_last_error": sa.Text(),
    "state_pnic_last_warning": sa.Text(),
    "state_pnic_last_warning_at": sa.DateTime(timezone=True),
    "state_pnic_object_count": sa.Integer(),
}


def upgrade() -> None:
    # SQLite で途中から再試行しても、既存の収集状態を保持する。
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    for name, type_ in _COLUMNS.items():
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, type_))


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column(_TABLE, name)
