"""インシデントの LLM の文と、プレビューの一時保存の表を追加する（Issue #555 の PR C1）。

Revision ID: a555c1b2c3d4
Revises: a574a1b2c3d4

- ``incident_llm_texts``: 生成した文。1 回の生成につき 1 行。インシデントの削除で一緒に消える。
- ``incident_llm_previews``: 送る前のプレビューの一時保存。``(owner_key, incident_id)`` で一意。
  ``expires_at`` を過ぎた行は ``purge_llm_previews`` のジョブが消す（索引はそのため）。

既存のインシデントには行が無いのが正常である。ID は連番の形に従わない（Issue 番号を先頭に入れた）。
親を付け替えるときは ``down_revision`` の 1 行と、``tests/test_db_session_migrations.py`` の
``test_incident_llm_tables_migration_round_trip`` の ``before`` を変える。
"""

import sqlalchemy as sa
from alembic import op

revision = "a555c1b2c3d4"
down_revision = "a574a1b2c3d4"
branch_labels = None
depends_on = None

_TEXTS = "incident_llm_texts"
_PREVIEWS = "incident_llm_previews"
_KIND = "kind IN ('investigation_summary', 'incident_summary_draft', 'report_draft')"
_SCOPE = "target_scope IN ('all', 'linked')"


def _incident_id() -> sa.Column:
    return sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False)


def _period() -> list[sa.Column]:
    return [
        sa.Column("period_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_to", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    # stamp のやり直しで移行が再実行されても、作った表と索引は残す。
    op.create_table(
        _TEXTS,
        sa.Column("id", sa.Integer(), primary_key=True),
        _incident_id(),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("target_scope", sa.String(16), nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
        *_period(),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column("input_summary", sa.JSON(), nullable=False),
        sa.Column("estimated_input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_chars", sa.Integer(), nullable=False),
        sa.Column("generated_by", sa.String(256), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_KIND, name="ck_incident_llm_texts_kind"),
        sa.CheckConstraint(_SCOPE, name="ck_incident_llm_texts_target_scope"),
        sqlite_autoincrement=True,
        if_not_exists=True,
    )
    op.create_index(
        "ix_incident_llm_texts_incident_id_generated_at", _TEXTS, ["incident_id", "generated_at"], if_not_exists=True,
    )
    op.create_index("ix_incident_llm_texts_generated_at_id", _TEXTS, ["generated_at", "id"], if_not_exists=True)
    op.create_table(
        _PREVIEWS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        _incident_id(),
        sa.Column("owner_key", sa.String(512), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("target_scope", sa.String(16), nullable=False),
        *_period(),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("reverse_map", sa.JSON(), nullable=False),
        sa.Column("refs", sa.JSON(), nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column("input_summary", sa.JSON(), nullable=False),
        sa.Column("estimated_input_tokens", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner_key", "incident_id", name="uq_incident_llm_previews_owner_incident"),
        sa.CheckConstraint(_KIND, name="ck_incident_llm_previews_kind"),
        sa.CheckConstraint(_SCOPE, name="ck_incident_llm_previews_target_scope"),
        if_not_exists=True,
    )
    op.create_index("ix_incident_llm_previews_incident_id", _PREVIEWS, ["incident_id"], if_not_exists=True)
    op.create_index("ix_incident_llm_previews_expires_at", _PREVIEWS, ["expires_at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table(_PREVIEWS)
    op.drop_table(_TEXTS)
