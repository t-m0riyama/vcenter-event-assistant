"""イベントを対象（vCenter と moid）で絞る条件（Issue #572 で作り、Issue #553 で共通にした）。

タイムライン（``POST /api/incident-timeline/view``）と、イベントの一覧（``GET /api/events`` の ``entity_moid``）が
同じ関数を使い、同じ対象・期間・スコアの下限なら同じイベントを返す。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import case, literal, or_, and_, select, text, union_all
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement, Label

from vcenter_event_assistant.db.models import RELATED_ENTITY_ROLE_PREDICATE, EventEntity, EventRecord
from vcenter_event_assistant.db.sqlite_hints import indexed_by
from vcenter_event_assistant.services.sql_like import equals_case_insensitive

RELATED_MOID_INDEX = "ix_event_entities_related_moid"


def primary_entity_match(
    entity_moid: str | None, entity: str | None = None, events: Any = EventRecord
) -> ColumnElement[bool] | None:
    """イベントの主な対象（events の列）が moid に一致する条件。moid が無ければ None。

    ``entity``（名前）を渡したときだけ、moid の無い古い行を名前（大文字と小文字だけを無視した完全一致）で拾う。
    ``events`` は events の表か別名。
    """
    if entity_moid is None:
        return None
    match_moid: ColumnElement[bool] = events.entity_moid == entity_moid
    if entity:
        match_moid = or_(
            match_moid,
            and_(
                or_(events.entity_moid.is_(None), events.entity_moid == ""),
                equals_case_insensitive(events.entity_name, entity),
            ),
        )
    return match_moid


def entity_event_match(
    vcenter_id: uuid.UUID | None, entity_moid: str | None, entity: str | None = None
) -> ColumnElement[bool] | None:
    """moid で絞るときのイベントの条件。主な対象の一致に、関連する対象（子の表）の一致を足す。moid が無ければ None。

    主な対象で一致するイベントの id と、子の表で同じ vCenter と moid を持つイベントの id を UNION ALL にし、
    相関のない ``events.id IN (...)`` 1 つにする（重なった id は IN の照合に影響しない）。
    主な対象の枝は ``primary_entity_match`` の OR を単純な条件ごとの枝に分け、どの枝も events の索引
    ``(vcenter_id, entity_moid)`` で引けるようにする（OR のままだと SQLite は vCenter の全イベントを読む）。
    子の表の枝は、所属の役割（``MEMBERSHIP_ENTITY_ROLES``）を除いた部分索引 ``ix_event_entities_related_moid``
    で引く。条件は索引と同じ文字列（``RELATED_ENTITY_ROLE_PREDICATE``）にする。所属の行を索引ごと除くので、
    クラスタで絞っても子の表の全行を読まない。
    実際の計画（10 万件で確認）: SQLite は events を ``(vcenter_id, occurred_at)`` の索引で期間を読み、各行の id を
    副問い合わせの結果（各枝は上の索引で引く）と照合する。PostgreSQL は各枝を索引で読み（子の表は Index Only
    Scan）、id の重複を HashAggregate で除いたあと、id ごとに ``events_pkey`` を引いて期間と vCenter を Filter で
    確かめる。そのため PostgreSQL の時間は、id の数（主な対象と関連する対象の行の合計）にほぼ比例する。
    子の表の枝には期間の条件が無いので、id の数は保持期間の全体で数える。
    ``主な対象の条件 OR id IN (子の表)`` の形にすると、PostgreSQL は OR の中の副問い合わせを索引の
    BitmapOr に入れられず、vCenter の期間内のイベントをすべて読む（10 万件で変更前の約 10 倍になった）。
    相関のある EXISTS は行ごとに子の表を引き、JOIN は子の行の数だけイベントが重なる。
    PostgreSQL 専用の ``id = ANY(ARRAY(...))`` も試したが、読む行の数が同じなので時間はほぼ変わらなかった。

    moid は vCenter の中でしか一意でないので、vCenter の指定が無いときは子の表を使わない（別の vCenter の
    同じ moid を拾わない）。/view と ``GET /api/events`` は、moid に vCenter を必須にしている。
    """
    primary = primary_entity_match(entity_moid, entity)
    if primary is None or vcenter_id is None:
        return primary
    own = aliased(EventRecord, name="primary_events")
    branches = [select(own.id).where(own.vcenter_id == vcenter_id, own.entity_moid == entity_moid)]
    if entity:
        # moid の無い古い行（NULL と空文字）を名前で拾う。primary_entity_match と同じ条件を枝に分けたもの
        branches += [
            select(own.id).where(
                own.vcenter_id == vcenter_id, missing, equals_case_insensitive(own.entity_name, entity)
            )
            for missing in (own.entity_moid.is_(None), own.entity_moid == "")
        ]
    branches.append(
        select(EventEntity.event_id)
        .where(
            EventEntity.vcenter_id == vcenter_id,
            EventEntity.entity_moid == entity_moid,
            text(f"event_entities.{RELATED_ENTITY_ROLE_PREDICATE}"),
        )
        # 統計の無い SQLite は、同じ先頭列の ix_event_entities_vcenter_id_entity_moid を選び、所属の行まで読む
        .with_hint(EventEntity.__table__, indexed_by(RELATED_MOID_INDEX), dialect_name="sqlite")
    )
    return EventRecord.id.in_(union_all(*branches))


def entity_match_column(
    vcenter_id: uuid.UUID | None, entity_moid: str | None, entity: str | None = None
) -> Label[str] | None:
    """一覧の各行が、主な対象として一致したか（``primary``）、関連する対象として一致したか（``related``）の列。

    Python で比べ直すと、名前の一致（SQLite の lower は ASCII だけを変える）が WHERE とずれうるので、SQL の同じ条件で
    読む。子の表には主な対象も入るので、「主な対象の条件が真なら primary、偽なら related」の一方向で決める。
    moid で絞らないとき、vCenter が無いとき（子の表を使わない）は None。
    """
    primary = primary_entity_match(entity_moid, entity)
    if primary is None or vcenter_id is None:
        return None
    return case((primary, literal("primary")), else_=literal("related")).label("entity_match")
