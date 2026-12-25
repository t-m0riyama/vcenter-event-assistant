"""通知先ごとの配送の表を作り、送信待ちをその下へ移す（Issue #576 の PR E1a）。

Revision ID: a576e1b2c3d4
Revises: a576c1d2e3f4

決まりは ``docs/plans/2026-12-22-alert-conditions-and-webhook.md`` の 2.5「配送の表」。

- ``alert_deliveries``: 履歴 1 行に 0 件以上の配送。結果が決まった後も残る。
- ``alert_delivery_outbox``: 送信待ち。``alert_notification_outbox`` の行を写し、古い表は消す。
- ``alert_states.alert_uid``: 最初の登録で入れるので、過去の行は NULL のまま。

送信待ちの無い（終わった）履歴には、配送の行を作らない。``alert_history`` は作り直さない（送信待ちが CASCADE で消える）。

SQLite は ``CREATE TABLE`` をすぐ確定するので、途中で止まると作った表だけが残る。stamp のやり直しでも同じ形になる
（``y6z7a8b9c0d1`` が空の古い表を作り直す）。どちらも流し直せるよう、無いものだけを作り、写していない行だけを写す。
古い索引と同時に存在するので、索引の名前は変える。
"""

import sqlalchemy as sa
from alembic import op

revision = "a576e1b2c3d4"
down_revision = "a576c1d2e3f4"
branch_labels = None
depends_on = None

_DELIVERIES, _OUTBOX, _OLD_OUTBOX = "alert_deliveries", "alert_delivery_outbox", "alert_notification_outbox"
_DUE = ["next_attempt_at", "created_at"]
# 両方の送信待ちの表に同じ名前である列。
_SHARED = (
    "subject, body, from_address, to_address, message_id, notification, created_at, expires_at, next_attempt_at"
)
_DOWNGRADED = "版を戻したため"


def _time(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _outbox_columns(*, mail_only_nullable: bool) -> list[sa.Column]:
    return [
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("from_address", sa.Text(), nullable=mail_only_nullable),
        sa.Column("to_address", sa.Text(), nullable=mail_only_nullable),
        sa.Column("message_id", sa.String(255), nullable=mail_only_nullable, unique=True),
        sa.Column("notification", sa.JSON(), nullable=False),
        _time("created_at"),
        _time("expires_at"),
        _time("next_attempt_at"),
    ]


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_alert_uid() -> bool:
    return "alert_uid" in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("alert_states")}


def _create_index(name: str, table: str, columns: list[str]) -> None:
    if name not in {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}:
        op.create_index(name, table, columns)


def upgrade() -> None:
    if not _has_alert_uid():
        op.add_column("alert_states", sa.Column("alert_uid", sa.Uuid(), nullable=True))
    if not _has_table(_DELIVERIES):
        op.create_table(
            _DELIVERIES,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("history_id", sa.Integer(), sa.ForeignKey("alert_history.id", ondelete="CASCADE"), nullable=False),
            sa.Column("channel", sa.String(16), nullable=False),
            sa.Column("is_mock", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("destination", sa.String(64), nullable=False),
            sa.Column("alert_uid", sa.Uuid(), nullable=True),
            sa.Column("sequence", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
            _time("last_attempt_at", nullable=True),
            _time("next_attempt_at", nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            # この制約の索引を、履歴を消すときの CASCADE も使う。
            sa.UniqueConstraint("history_id", "channel", "destination", name="uq_alert_deliveries_history_destination"),
            sqlite_autoincrement=True,
        )
    if not _has_table(_OUTBOX):
        op.create_table(
            _OUTBOX,
            sa.Column(
                "delivery_id", sa.Integer(), sa.ForeignKey(f"{_DELIVERIES}.id", ondelete="CASCADE"), primary_key=True,
                autoincrement=False,
            ),
            *_outbox_columns(mail_only_nullable=True),
        )
    _create_index("ix_alert_delivery_outbox_due", _OUTBOX, _DUE)
    if not _has_table(_OLD_OUTBOX):
        return
    # 履歴の状態が送信待ちでない行は、起きないはずだが、前の版は送信待ちの行だけを見て送るので、同じく送る。
    # 宛先の無い行はモックでしか作られない（前の版は、モックの行が 1 回失敗すると履歴の channel を email に変えた）。
    op.execute(sa.text(f"""
        INSERT INTO {_DELIVERIES} (history_id, channel, is_mock, destination, status, attempt_count, last_attempt_at,
            next_attempt_at, error_message)
        SELECT h.id, 'email', (h.channel = 'mock' OR o.to_address = '(unset)'), 'email',
            CASE WHEN h.delivery_status IN ('pending', 'retrying') THEN h.delivery_status ELSE 'pending' END,
            COALESCE(h.attempt_count, 0), h.last_attempt_at, o.next_attempt_at, h.error_message
        FROM {_OLD_OUTBOX} o JOIN alert_history h ON h.id = o.history_id
        WHERE NOT EXISTS (SELECT 1 FROM {_DELIVERIES} d WHERE d.history_id = h.id AND d.channel = 'email')
        ORDER BY o.created_at, h.id
    """))
    op.execute(sa.text(f"""
        INSERT INTO {_OUTBOX} (delivery_id, {_SHARED})
        SELECT d.id, {", ".join("o." + name for name in _SHARED.split(", "))}
        FROM {_OLD_OUTBOX} o JOIN {_DELIVERIES} d ON d.history_id = o.history_id AND d.channel = 'email'
        WHERE NOT EXISTS (SELECT 1 FROM {_OUTBOX} n WHERE n.delivery_id = d.id)
    """))
    op.drop_table(_OLD_OUTBOX)


def downgrade() -> None:
    if not _has_table(_OLD_OUTBOX):
        op.create_table(
            _OLD_OUTBOX,
            sa.Column("history_id", sa.Integer(), sa.ForeignKey("alert_history.id", ondelete="CASCADE"), primary_key=True),
            *_outbox_columns(mail_only_nullable=False),
        )
    _create_index("ix_alert_outbox_due", _OLD_OUTBOX, _DUE)
    if _has_table(_DELIVERIES) and _has_table(_OUTBOX):
        op.execute(sa.text(f"""
            INSERT INTO {_OLD_OUTBOX} (history_id, {_SHARED})
            SELECT d.history_id, {", ".join("o." + name for name in _SHARED.split(", "))}
            FROM {_OUTBOX} o JOIN {_DELIVERIES} d ON d.id = o.delivery_id
            WHERE d.channel = 'email'
                AND NOT EXISTS (SELECT 1 FROM {_OLD_OUTBOX} n WHERE n.history_id = d.history_id)
        """))
        # 前の版は、モックかどうかを履歴の channel だけで見分ける。まとめの値（後の版）が入っていても、メールの値に戻す。
        mail = f"FROM {_DELIVERIES} d WHERE d.history_id = alert_history.id AND d.channel = 'email'"
        op.execute(sa.text(f"""
            UPDATE alert_history SET
                channel = (SELECT CASE WHEN d.is_mock THEN 'mock' ELSE 'email' END {mail}),
                delivery_status = (SELECT d.status {mail}),
                success = (SELECT CASE WHEN d.status = 'retrying' THEN false END {mail}),
                attempt_count = (SELECT d.attempt_count {mail}),
                last_attempt_at = (SELECT d.last_attempt_at {mail}),
                next_attempt_at = (SELECT d.next_attempt_at {mail}),
                error_message = (SELECT d.error_message {mail})
            WHERE id IN (SELECT history_id FROM {_OLD_OUTBOX})
        """))
    # 送信待ちの無い pending・retrying は、保持期間の削除の対象にならず残り続けるので、失敗で終わらせる。
    op.execute(sa.text(f"""
        UPDATE alert_history SET delivery_status = 'failed', success = false, next_attempt_at = NULL,
            error_message = '{_DOWNGRADED}'
        WHERE delivery_status IN ('pending', 'retrying') AND id NOT IN (SELECT history_id FROM {_OLD_OUTBOX})
    """))
    for table in (_OUTBOX, _DELIVERIES):
        if _has_table(table):
            op.drop_table(table)
    if _has_alert_uid():
        op.drop_column("alert_states", "alert_uid")
