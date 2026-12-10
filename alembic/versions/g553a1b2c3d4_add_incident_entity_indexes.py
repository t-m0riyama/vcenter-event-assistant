"""Add (vcenter_id, entity_moid) indexes to the incident event and alert copies.

The entity detail screen (Issue #553 PR F) looks up incidents by the target they copied.

Revision ID: g553a1b2c3d4
Revises: h562a1b2c3d4
"""

from alembic import op
import sqlalchemy as sa

revision = "g553a1b2c3d4"
down_revision = "h562a1b2c3d4"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_incident_events_entity", "incident_events"),
    ("ix_incident_alerts_entity", "incident_alerts"),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for name, table in INDEXES:
        if not any(index["name"] == name for index in inspector.get_indexes(table)):
            op.create_index(name, table, ["vcenter_id", "entity_moid"])


def downgrade() -> None:
    for name, table in INDEXES:
        op.drop_index(name, table_name=table)
