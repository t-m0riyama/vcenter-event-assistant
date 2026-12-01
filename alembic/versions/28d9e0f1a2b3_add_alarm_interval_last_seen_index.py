"""Add a last_seen_at-only index for alarm history without a vCenter filter."""

from alembic import op

revision = "28d9e0f1a2b3"
down_revision = "17c8d9e0f1a2"
branch_labels = None
depends_on = None

_TABLE = "vcenter_alarm_intervals"
_INDEX = "ix_vcenter_alarm_intervals_last_seen_at"


def upgrade() -> None:
    op.create_index(_INDEX, _TABLE, ["last_seen_at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE, if_exists=True)
