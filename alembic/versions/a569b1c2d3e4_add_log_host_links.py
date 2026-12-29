"""ログのホストの表記と、インベントリのホストの moid の対応の表を足す（Issue #569 の PR B1a）。

Revision ID: a569b1c2d3e4
Revises: a576e3a4b5c6

空の表を作るだけで、既存の行には触れない。決まりは ``docs/plans/2026-12-29-log-kinds-and-host-moid.md`` の 2.3。
戻すと対応は消える。ログの行は残る。
"""

import sqlalchemy as sa
from alembic import op

revision = "a569b1c2d3e4"
down_revision = "a576e3a4b5c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite で途中まで適用された移行を流し直せるようにする。
    op.create_table(
        "log_host_links",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("created_by", sa.String(256), nullable=False),
        sa.Column("updated_by", sa.String(256), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revision", sa.Uuid, nullable=False),
        sa.Column("vcenter_id", sa.Uuid, sa.ForeignKey("vcenters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("host", sa.String(512), nullable=False),
        sa.Column("host_key", sa.String(512), nullable=False),
        sa.Column("host_moid", sa.String(256), nullable=False),
        sa.Column("host_name", sa.String(1024), nullable=False),
        sa.Column("vcenter_instance_uuid", sa.String(256)),
        sa.UniqueConstraint("vcenter_id", "host_key", name="uq_log_host_links_host"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("log_host_links")
