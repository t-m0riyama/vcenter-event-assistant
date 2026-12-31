"""分散スイッチの構成の記録の成否の列を、inventory_sync_states に足す（Issue #567 の PR D1b）。

Revision ID: b567d1b2c3d4
Revises: a567c1b2c3d4

空の列を足すだけで、既存の行には触れない。戻すと列は消える。分散スイッチの今の値の行は、前の版が構成を保存する
ときに消え、差分の行は残る。もう一度上げると列が空なので、次に読めた回に記録をやり直す。
"""

import sqlalchemy as sa
from alembic import op

revision = "b567d1b2c3d4"
down_revision = "a567c1b2c3d4"
branch_labels = None
depends_on = None

_TABLE = "inventory_sync_states"
_COLUMNS = {
    "config_dvs_instance_uuid": sa.String(256),
    "config_dvs_first_success_at": sa.DateTime(timezone=True),
    "config_dvs_last_started_at": sa.DateTime(timezone=True),
    "config_dvs_last_success_at": sa.DateTime(timezone=True),
    "config_dvs_last_failure_at": sa.DateTime(timezone=True),
    "config_dvs_last_error": sa.Text(),
    "config_dvs_last_warning": sa.Text(),
    "config_dvs_last_warning_at": sa.DateTime(timezone=True),
    "config_dvs_object_count": sa.Integer(),
    "config_dvs_empty_held": sa.String(64),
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
