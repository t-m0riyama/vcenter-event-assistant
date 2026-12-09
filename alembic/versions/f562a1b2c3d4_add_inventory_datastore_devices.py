"""データストアと LUN の対応の表と、収集の状態の mapping_* の列を追加する（Issue #562 の PR C）。

Revision ID: f562a1b2c3d4
Revises: e562a1b2c3d4

ID は連番の形に従わない（Issue 番号を先頭に入れた）。NFS の接続先（``storage.nfs``）は Issue #564 の
状態の表に書くので、ここでは足さない。
"""

import sqlalchemy as sa
from alembic import op

revision = "f562a1b2c3d4"
down_revision = "e562a1b2c3d4"
branch_labels = None
depends_on = None

_STATES = "inventory_storage_sync_states"
_TABLE = "inventory_datastore_devices"
_COLUMNS = (
    ("mapping_instance_uuid", sa.String(256)),
    ("mapping_first_success_at", sa.DateTime(timezone=True)),
    ("mapping_last_started_at", sa.DateTime(timezone=True)),
    ("mapping_last_success_at", sa.DateTime(timezone=True)),
    ("mapping_last_failure_at", sa.DateTime(timezone=True)),
    ("mapping_last_error", sa.Text()),
    ("mapping_last_warning", sa.Text()),
    ("mapping_last_warning_at", sa.DateTime(timezone=True)),
    ("mapping_object_count", sa.Integer()),
)


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_STATES)}
    # stamp のやり直しで移行が再実行されても、足した列は残す。
    with op.batch_alter_table(_STATES) as batch:
        for name, kind in _COLUMNS:
            if name not in existing:
                batch.add_column(sa.Column(name, kind))
        if "mapping_empty_held" not in existing:
            batch.add_column(
                sa.Column("mapping_empty_held", sa.Boolean, nullable=False, server_default=sa.false())
            )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "vcenter_id",
            sa.Uuid,
            sa.ForeignKey("vcenters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("datastore_moid", sa.String(256), nullable=False),
        sa.Column("datastore_name", sa.String(1024)),
        sa.Column("device_element", sa.String(512), nullable=False),
        sa.Column("disk_name", sa.String(1024), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True)),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from",
            name="ck_inventory_datastore_devices_valid_period",
        ),
        if_not_exists=True,
    )
    op.create_index(
        "uq_inventory_datastore_devices_open",
        _TABLE,
        ["vcenter_id", "datastore_moid", "device_element"],
        unique=True,
        sqlite_where=sa.text("valid_to IS NULL"),
        postgresql_where=sa.text("valid_to IS NULL"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_inventory_datastore_devices_device",
        _TABLE,
        ["vcenter_id", "device_element", "valid_from"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_inventory_datastore_devices_valid_to", _TABLE, ["valid_to"], if_not_exists=True
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
    with op.batch_alter_table(_STATES) as batch:
        batch.drop_column("mapping_empty_held")
        for name, _ in reversed(_COLUMNS):
            batch.drop_column(name)
