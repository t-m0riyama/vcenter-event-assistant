"""障害パターンの定義の始まりの表を追加する（Issue #575 の PR B2）。

Revision ID: a575b1c2d3e4
Revises: b567d1b2c3d4

記録のカーソルのある vCenter に、この時点の組み込み 8 種類の行を入れる。時刻はその ``recorded_since``、ハッシュは
空（「今の定義と同じ」と読む）なので、今ある環境の過去の回数は変わらない。

戻すときは、vCenter の ``recorded_since`` を一番遅いパターンの始まりまで進めてから、表を消す。前の版はパターンごとの
始まりを知らないので、進めないと、行数の上限で省いた範囲を「記録した」と告げる。まだ記録していない（空の）行が
あれば、戻した時刻まで進める。そのぶん、ほかのパターンの回数も数え直しになる。

親を付け替えるときは ``down_revision`` の 1 行と、``tests/test_db_session_migrations.py`` の同じ値を変える。
"""

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "a575b1c2d3e4"
down_revision = "b567d1b2c3d4"
branch_labels = None
depends_on = None

_TABLE = "event_pattern_starts"
# 後で定義が増えても変えない（増えた定義は、記録のジョブがその回の時刻で足す）。
_PATTERN_IDS = (
    "host-conn-flapping", "host-reconnect-failed", "apd-timeout", "apd-repeated",
    "nic-link-flapping", "ha-failover", "vmotion-failures", "pdl",
)


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("vcenter_id", sa.Uuid(), sa.ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("pattern_id", sa.String(64), primary_key=True),
            sa.Column("definition_hash", sa.String(64), nullable=False, server_default=""),
            sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        )
    # 表だけができて止まった後の再実行でも行が入るよう、無い行だけを足す。
    statement = sa.text(
        f"INSERT INTO {_TABLE} (vcenter_id, pattern_id, definition_hash, effective_from, started_at) "
        "SELECT c.vcenter_id, CAST(:pattern AS VARCHAR(64)), '', c.recorded_since, c.recorded_since "
        "FROM event_pattern_record_cursors c WHERE NOT EXISTS ("
        f"SELECT 1 FROM {_TABLE} s WHERE s.vcenter_id = c.vcenter_id AND s.pattern_id = :pattern)"
    )
    for pattern_id in _PATTERN_IDS:
        bind.execute(statement, {"pattern": pattern_id})


def downgrade() -> None:
    at = sa.DateTime(timezone=True)
    starts = sa.table(_TABLE, sa.column("vcenter_id", sa.Uuid()), sa.column("started_at", at))
    cursors = sa.table(
        "event_pattern_record_cursors", sa.column("vcenter_id", sa.Uuid()), sa.column("recorded_since", at),
    )
    now = sa.literal(datetime.now(timezone.utc), at)
    latest = (
        sa.select(sa.func.max(sa.func.coalesce(starts.c.started_at, now)))
        .where(starts.c.vcenter_id == cursors.c.vcenter_id).scalar_subquery()
    )
    op.execute(cursors.update().where(cursors.c.recorded_since < latest).values(recorded_since=latest))
    op.drop_table(_TABLE)
