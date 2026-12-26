"""ルールに通知先の一覧を足し、発火を知らせた先が「分からない」状態の行を無くす（Issue #576 の PR E3a）。

Revision ID: a576e3a4b5c6
Revises: a576e2b3c4d5

決まりは ``docs/plans/2026-12-22-alert-conditions-and-webhook.md`` の 2.5「ルールごとの通知先」と 2.6。

- ``alert_rules.notify_targets``: NULL はメールだけ（今までと同じ）。過去のルールは埋めない。
- ``alert_states.open_targets``: NULL の行だけを埋める。この版より前の通知先はメールしか無いので、発火中と ``stale`` は
  ``["email"]``、ほかは ``[]``。値のある行（発火を知らせていない ``[]`` を含む）は変えない。JSON の ``null`` の行も
  埋める（アプリは書かないが、手で入れた行などで残ると、NULL と同じ「分からない」と読まれるため）。

戻すとき、対象を列に持たない行は NULL に戻す。前の版は、この行を発火させても ``open_targets`` を書かない。``[]`` を残すと、
通知履歴の画面が「解消しても知らせない」と誤り、もう一度上げたときに回復のメールが届かない。対象を列に持つ行は、前の版も
この列を使うので残し、前の版が送れない Webhook の名前だけを外す。

``alert_rules`` は作り直さない（状態と履歴が CASCADE で消える）。
"""

import sqlalchemy as sa
from alembic import op

revision = "a576e3a4b5c6"
down_revision = "a576e2b3c4d5"
branch_labels = None
depends_on = None

_TABLE, _COLUMN, _EMAIL = "alert_rules", "notify_targets", "email"
_states = sa.table(
    "alert_states",
    sa.column("id", sa.Integer),
    sa.column("state", sa.String),
    sa.column("vcenter_id", sa.Uuid),
    sa.column("open_targets", sa.JSON(none_as_null=True)),
)


def _has_column() -> bool:
    return _COLUMN in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    # SQLite は、途中で止まると足した列だけが残る。流し直せるよう、列があっても値の無い行を埋める。
    if not _has_column():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.JSON(), nullable=True))
    column = _states.c.open_targets
    unknown = sa.or_(column.is_(sa.null()), sa.cast(column, sa.Text) == "null")
    open_now = _states.c.state.in_(("firing", "stale"))
    op.execute(_states.update().where(unknown, open_now).values(open_targets=[_EMAIL]))
    op.execute(_states.update().where(unknown).values(open_targets=[]))


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(_states.update().where(_states.c.vcenter_id.is_(None)).values(open_targets=sa.null()))
    rows = connection.execute(sa.select(_states.c.id, _states.c.open_targets).where(_states.c.vcenter_id.is_not(None)))
    for state_id, targets in rows.all():
        kept = [name for name in targets or [] if name == _EMAIL]
        if targets is not None and kept != targets:
            connection.execute(_states.update().where(_states.c.id == state_id).values(open_targets=kept))
    # ALTER TABLE ... DROP COLUMN（SQLite は 3.35 以降）で、表を作り直さずに消す。
    if _has_column():
        op.drop_column(_TABLE, _COLUMN)
