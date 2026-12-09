"""状態の表と変化の表に、キーと要素で引く索引を足す（Issue #562 の PR F1a）。

Revision ID: g562a1b2c3d4
Revises: f562a1b2c3d4

``storage.mount`` は、moid がホスト、要素がデータストアの moid である。データストアから「どのホストが
マウントしているか」と、その変化を引くとき、今の索引（moid が先頭）は vCenter の行の全体を読む。
要注意のホストの「届かないマウント」も、キーで絞ってから JSON の中の値で判定する。

索引は通常の ``CREATE INDEX`` で作る（ほかの移行と同じ）。PostgreSQL では作る間、表への書き込みが待つが、
移行はアプリの起動の前（収集のジョブが動く前）に流れるので、待つ書き込みは無い。
"""

from alembic import op

revision = "g562a1b2c3d4"
down_revision = "f562a1b2c3d4"
branch_labels = None
depends_on = None

_INDEXES = (
    (
        "ix_inventory_entity_states_key_element",
        "inventory_entity_states",
        ["vcenter_id", "key", "element"],
    ),
    (
        "ix_inventory_entity_state_changes_key_element",
        "inventory_entity_state_changes",
        ["vcenter_id", "key", "element", "observed_at"],
    ),
)


def upgrade() -> None:
    for name, table, columns in _INDEXES:
        op.create_index(name, table, columns, if_not_exists=True)


def downgrade() -> None:
    for name, table, _ in reversed(_INDEXES):
        op.drop_index(name, table_name=table, if_exists=True)
