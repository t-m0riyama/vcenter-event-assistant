"""Add the partial index for timeline related-entity matching (Issue #572).

The timeline filter by moid also matches the child table event_entities. Membership roles
(computeResource, datacenter) are on almost every event and are not counted, so the index leaves
them out. Without it, filtering by a cluster reads every child row of the cluster.

Revision ID: c572e1a7d0b4
Revises: 7d8e9f0a1b2c

The ID does not follow the sequential pattern. It comes after 6c7d8e9f0a1b (Issue #570, event
arguments) and 7d8e9f0a1b2c (Issue #571, collector runs).
"""

import sqlalchemy as sa
from alembic import op

revision = "c572e1a7d0b4"
down_revision = "7d8e9f0a1b2c"
branch_labels = None
depends_on = None

# incident_timeline_view.RELATED_ENTITY_ROLE_PREDICATE と同じ文字列（移行は書いた時点の値で固定する）
_PREDICATE = "role NOT IN ('computeResource', 'datacenter')"


def upgrade() -> None:
    indexes = sa.inspect(op.get_bind()).get_indexes("event_entities")
    if not any(index["name"] == "ix_event_entities_related_moid" for index in indexes):
        op.create_index(
            "ix_event_entities_related_moid",
            "event_entities",
            ["vcenter_id", "entity_moid", "event_id"],
            sqlite_where=sa.text(_PREDICATE),
            postgresql_where=sa.text(_PREDICATE),
        )


def downgrade() -> None:
    op.drop_index("ix_event_entities_related_moid", table_name="event_entities")
