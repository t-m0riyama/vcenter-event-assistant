"""VM とホストの今の状態と、その変化を同じトランザクションで更新する（Issue #564）。

規則の正本は ``docs/plans/2026-12-08-entity-state.md`` の 3.3〜3.6 と 4 章である。

- 保存の関数は、渡された規則のキーの集合だけを対象にする。再設定・要素の消去・対象の消去の
  どれも、集合の外のキー（Issue #562 の ``storage.lun`` など）の行には触れない。
- 新しく作られた行は変化を作らない。値が変わったら、履歴に残すキーだけ変化の行を作る。
- 対象は見えているのに要素が観測から消えたら、行を消し、履歴に残すキーでは ``removed`` を作る。
  対象そのもの（moid）が観測から消えたら、行を消すだけにする（構成の記録と同じ）。
- 持ち越し（読めなかったキー）の行は、値も ``verified_at`` も動かさない。
- 要素を持たないキーは、観測のたびに値・持ち越し・消去（``cleared``）のどれかで渡す。
  どれにも無いと ``ValueError`` にし、行を黙って消さない。
- 保存の範囲（``moids``）を渡したときは、範囲の中の対象の行だけを読み・比べ・消す。範囲の外の
  対象の行・変化の行には触れない（Issue #562 の PR E2a。ホストを数台ずつ読むジョブのため）。
  渡さないときは今までどおり、観測に無い対象の行をすべて消す。
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import batched
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import bindparam, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.config_values import (
    MAX_DIFF_VALUE_LENGTH,
    Value,
    encode,
    value_hash,
)
from vcenter_event_assistant.db.models import (
    InventoryEntityState,
    InventoryEntityStateChange,
    InventorySyncState,
)

type StateValue = dict[str, Value]

MAX_ELEMENT_LENGTH = 512
DEFAULT_MAX_VALUE_BYTES = 1024
# 起動時刻の差がこれ未満の揺れは、変化にしない（計画書 2.4 の 7）。
BOOT_TIME_TOLERANCE = timedelta(seconds=60)
# 大量の変化の警告。構成の記録（services/inventory_config.py）と同じしきい値。
_WARNING_MIN_COMPARED = 20


# 要約に残す元の要素の文字数。要約そのものが上限を超えないように切る。
_SUMMARY_ELEMENT_CHARS = 128


def _too_large(value: StateValue, size: int, digest: str, limit: int) -> StateValue:
    # 大きさが同じで中身が違う値の要約を、変化の行で見分けられるようにハッシュの先頭を残す。
    summary: StateValue = {"truncated": True, "bytes": size, "hash": digest[:16]}
    element = value.get("element")
    if element is None:
        return summary
    # 元の要素は長さに上限が無い。先頭だけを残し、それでも上限を超えるなら要素を残さない。
    text = element if isinstance(element, str) else encode(element)
    kept: StateValue = {**summary, "element": text[:_SUMMARY_ELEMENT_CHARS]}
    if len(text) > _SUMMARY_ELEMENT_CHARS:
        kept["element_truncated"] = True
    return kept if len(encode(kept).encode("utf-8")) <= limit else summary


@dataclass(frozen=True)
class StateKeyRule:
    """キーごとの保存の規則（計画書 3.5）。"""

    history: bool = True
    # 要素を持つキーか。要素を持たないキーは element が空文字の 1 行だけを持つ。
    elements: bool = False
    # このキーを持つ対象の種類（``ObservedEntity.entity_type``）。None ならすべての種類。
    entity_types: frozenset[str] | None = None
    max_value_bytes: int = DEFAULT_MAX_VALUE_BYTES
    compare: Literal["hash", "boot_time"] = "hash"
    # 上限を超えた値の代わりに保存する要約。無ければ大きさだけを残す。
    summarize: Callable[[StateValue], StateValue] | None = None
    format: int = 1
    # 比べる項目。指定したら value_hash はこの項目だけから作る（センサーは状態だけ。読み値は比べない）。
    hash_fields: tuple[str, ...] | None = None
    # ハッシュが同じでも、観測のたびに今の値を書き換える（verified_at と同じ UPDATE で書く）。
    # 比べない項目（センサーの読み値）を、変化の行を作らずに新しくするため。
    refresh_value: bool = False
    # 1 つの対象・キーで消えた要素がこの数を超えたら、removed の行の代わりに要約の行
    # （kind = summary、new_value = {"removed": 件数}）を 1 つだけ作る。ID の付け方が変わったときなど。
    removal_summary_over: int | None = None

    def digest(self, value: StateValue) -> str:
        if self.hash_fields is None:
            return value_hash(value)
        return value_hash({name: value.get(name) for name in self.hash_fields})

    def applies_to(self, entity_type: str) -> bool:
        return self.entity_types is None or entity_type in self.entity_types


# 要素の値の要約に残す名前の文字数（3 バイトの文字でも上限の内に収まる長さ）。
_SUMMARY_NAME_CHARS = 64


def _keep_fields(*fields: str) -> Callable[[StateValue], StateValue]:
    """状態の項目を残す要約を作る。名前は先頭だけにし、ほかの項目は落とす。

    センサーとハードウェアの要素は、名前（多バイトの文字）で上限を超えても、要約に状態が
    残らないと今の値から状態が消えてしまう（比べるのはハッシュなので変化の判定は変わらない）。
    """

    def summarize(value: StateValue) -> StateValue:
        name = value.get("name")
        summary: StateValue = {"truncated": True}
        if isinstance(name, str):
            summary["name"] = name[:_SUMMARY_NAME_CHARS]
        for field_name in fields:
            summary[field_name] = value.get(field_name)
        return summary

    return summarize


_VM = frozenset({"VirtualMachine"})
_HOST = frozenset({"HostSystem"})
_DATASTORE = frozenset({"Datastore"})
# vCenter 単位の対象（Issue #565 の 2 つ目。計画書 3.5・3.9）。moid と種類はどちらも ServiceInstance。
VCENTER_MOID = "ServiceInstance"
VCENTER_ENTITY_TYPE = "ServiceInstance"
VCENTER_KEYS = ("vcenter.license", "vcenter.licenses", "vcenter.certificate")
_VCENTER = frozenset({VCENTER_ENTITY_TYPE})
# ライセンスの割り当ての値で比べる項目。割り当て先の表示名（entity_name）は比べず、毎回書き直す。
LICENSE_HASH_FIELDS = ("license_name", "edition_key", "evaluation", "target", "expires_at", "expiration")
# センサーの要素が一度にこの数を超えて消えたら、removed の行を要約の 1 行にする。
SENSOR_REMOVAL_SUMMARY_OVER = 20
# 本書のジョブ（VM とホストの状態）が書くキー。再設定と消去の範囲もこの集合に限る。
ENTITY_STATE_RULES: Mapping[str, StateKeyRule] = {
    "vm.power": StateKeyRule(entity_types=_VM),
    "vm.tools": StateKeyRule(entity_types=_VM),
    "vm.heartbeat": StateKeyRule(entity_types=_VM),
    "vm.snapshots": StateKeyRule(entity_types=_VM),
    "host.boot": StateKeyRule(entity_types=_HOST, compare="boot_time"),
    "host.maintenance": StateKeyRule(entity_types=_HOST),
    "host.connection": StateKeyRule(entity_types=_HOST, history=False),
    # Issue #561: ホストとデータストアの overallStatus、ホストのセンサー（計画書 3.7）。
    "host.overall_status": StateKeyRule(entity_types=_HOST),
    # 取得の要約は、取得できたか（available・runtime）だけを比べる。件数と held（要素の急な減りの
    # 印）は比べず、値は毎回書き直す。印の付け外しや件数の揺れを変化に数えると、20 台以上が同時に
    # 持ち越す回と回復の回に大量の変化の警告が出るため（履歴は残さないキーなので、行は増えない）。
    "host.sensors": StateKeyRule(
        entity_types=_HOST,
        history=False,
        hash_fields=("available", "runtime"),
        refresh_value=True,
    ),
    "host.sensor": StateKeyRule(
        entity_types=_HOST,
        elements=True,
        hash_fields=("health",),
        refresh_value=True,
        removal_summary_over=SENSOR_REMOVAL_SUMMARY_OVER,
        summarize=_keep_fields("type", "health"),
    ),
    "host.hardware_status": StateKeyRule(
        entity_types=_HOST,
        elements=True,
        hash_fields=("status",),
        removal_summary_over=SENSOR_REMOVAL_SUMMARY_OVER,
        summarize=_keep_fields("category", "status"),
    ),
    "datastore.overall_status": StateKeyRule(entity_types=_DATASTORE),
    # Issue #565: ホストと vCenter の時刻の差（計画書 3.8）。差の数値は毎回少し揺れるので、しきい値を
    # 超えたか（exceeds）だけを比べ、数値は変化の行を作らずに毎回書き直す。
    "host.time": StateKeyRule(
        entity_types=_HOST, hash_fields=("exceeds",), refresh_value=True
    ),
    # NTP の設定（サーバーの一覧・サービスの動作・方針・PTP）。値の全体を比べる。上限を超えたら
    # サーバーの一覧だけを落とし、要注意の判定に使う項目（件数・動作・方針・方式）は残す。
    "host.ntp": StateKeyRule(
        entity_types=_HOST,
        summarize=lambda value: {
            "truncated": True,
            "protocol": value.get("protocol"),
            "servers": None,
            "server_count": value.get("server_count"),
            "running": value.get("running"),
            "policy": value.get("policy"),
            "ptp_running": value.get("ptp_running"),
        },
    ),
    # Issue #565 の 2 つ目: ホストの証明書の期限（計画書 3.9）。値は {not_after, status} で、全体を
    # 比べる（期限が変わった・vCenter の判定の status が変わったときに履歴を残す）。残りの日数は
    # 保存せず、API の要求のたびに今の時刻と比べる。
    "host.certificate": StateKeyRule(entity_types=_HOST),
    # ライセンスの割り当て。要素は割り当て先の entityId（1 つの対象に 1 つの割り当て）。キーの文字列は
    # 保存しない。上限を超えたら表示名を先頭だけにし、期限の項目は残す。
    "vcenter.license": StateKeyRule(
        entity_types=_VCENTER,
        elements=True,
        hash_fields=LICENSE_HASH_FIELDS,
        refresh_value=True,
        removal_summary_over=SENSOR_REMOVAL_SUMMARY_OVER,
        summarize=lambda value: {
            "truncated": True,
            **{name: value.get(name) for name in LICENSE_HASH_FIELDS if name != "license_name"},
            "license_name": str(value.get("license_name") or "")[:_SUMMARY_NAME_CHARS],
            "entity_name": str(value.get("entity_name") or "")[:_SUMMARY_NAME_CHARS],
        },
    ),
    # 割り当ての件数の要約（読めたかの印にも使う）。履歴は残さず、毎回書き直す。
    "vcenter.licenses": StateKeyRule(
        entity_types=_VCENTER, history=False, hash_fields=("assignments",), refresh_value=True
    ),
    # vCenter の TLS の証明書（接続の相手の証明書）の期限。
    "vcenter.certificate": StateKeyRule(entity_types=_VCENTER),
}
# 収集の状態の件数（state_object_count）に数える種類。画面は「VM とホスト N 件」と出す。
COUNTED_ENTITY_TYPES = frozenset({"VirtualMachine", "HostSystem"})


@dataclass
class ObservedEntity:
    """1 つの対象の観測。

    ``values`` は ``(key, element)`` ごとの正規化した値。要素の無いキーは element を空文字にする。
    ``carry_over`` のキーは読めなかったものとして、そのキーの行をすべてそのまま残す。
    ``cleared`` のキーは、意図して今の値の行を消す（例: ``host.connection`` を読めなかった）。
    履歴に残すキーなら ``removed`` の変化を作る。

    要素を持たないキーは、``values``・``carry_over``・``cleared`` のちょうど 1 つに入れる。
    要素を持つキーが ``values`` に無ければ、要素が 1 つも無いものとして行を消す。

    呼び出し元（PR D の読み取り）への条件: 切断中の対象も ``entities`` に入れ、
    ``host.connection`` 以外の全キーを ``carry_over`` にする。``entities`` から外した対象は、
    見えなくなったものとして行がすべて消える。
    """

    entity_type: str
    name: str | None
    values: dict[tuple[str, str], StateValue] = field(default_factory=dict)
    carry_over: set[str] = field(default_factory=set)
    cleared: set[str] = field(default_factory=set)
    # 要素を持つキーのうち、観測に無い要素を消さないキー（Issue #562 の PR E2b の light）。
    # 観測に無い要素は値も verified_at も変えず、removed と要約の行も書かない。
    keep_unseen: set[str] = field(default_factory=set)


@dataclass
class EntityStateObservation:
    """1 回の状態の観測。

    呼び出し元（PR D）への条件:

    - ``entities`` に無い対象の行は消える。読み取りが 0 件だった観測や、途中で失敗した観測を
      成功として渡さない（失敗は ``record_entity_state_failure`` で記録する）。
    - 関係の保存とは別の ``session_scope`` で、vCenter ごとのロックの内側で呼ぶ。同じセッションで
      呼ぶと、状態の保存の失敗が関係の保存まで巻き戻す。
    """

    instance_uuid: str
    # 読み始めの時刻（verified_at に使う）と、観測の完了の時刻（変化の observed_at）。
    started_at: datetime
    observed_at: datetime
    entities: dict[str, ObservedEntity]
    # 正規化の側でしか分からない警告（例: host.connection を読めなかった）。
    warnings: list[str] = field(default_factory=list)


@dataclass
class StateApplyResult:
    compared: Counter[str] = field(default_factory=Counter)
    changed: Counter[str] = field(default_factory=Counter)
    warnings: list[str] = field(default_factory=list)


def element_id(element: str) -> str:
    """512 文字を超える要素は、SHA-256 の 16 進の先頭 32 文字に置き換える（3.5）。"""
    if len(element) <= MAX_ELEMENT_LENGTH:
        return element
    return hashlib.sha256(element.encode("utf-8")).hexdigest()[:32]


def _fit(rule: StateKeyRule, value: StateValue, digest: str) -> tuple[StateValue, bool]:
    """上限を超えた値を要約に置き換える。今の値の JSON は切り詰めない。"""
    size = len(encode(value).encode("utf-8"))
    if size <= rule.max_value_bytes:
        return value, False
    if rule.summarize is not None:
        summary = rule.summarize(value)
        if len(encode(summary).encode("utf-8")) <= rule.max_value_bytes:
            return summary, True
    return _too_large(value, size, digest, rule.max_value_bytes), True


def _text(value: StateValue | None) -> tuple[str | None, bool]:
    if value is None:
        return None, False
    text = encode(value)
    return text[:MAX_DIFF_VALUE_LENGTH], len(text) > MAX_DIFF_VALUE_LENGTH


def _boot_time(value: Any) -> datetime | None:
    raw = value.get("boot_time") if isinstance(value, dict) else None
    if not isinstance(raw, str):
        return None
    try:
        return as_utc(datetime.fromisoformat(raw))
    except ValueError:
        return None


def _check(moid: str, entity: ObservedEntity, rules: Mapping[str, StateKeyRule]) -> None:
    """値・持ち越し・消去の渡し方が規則に合うかを確かめる。行を黙って消さないため。"""
    for key in entity.carry_over | entity.cleared:
        if key not in rules or not rules[key].applies_to(entity.entity_type):
            raise ValueError(f"規則に無い状態のキーです: {key}（{moid}）")
    if entity.carry_over & entity.cleared:
        raise ValueError(
            f"持ち越しと消去の両方に入ったキーがあります: {sorted(entity.carry_over & entity.cleared)}（{moid}）"
        )
    observed = set()
    for key, element in entity.values:
        rule = rules.get(key)
        if rule is None or not rule.applies_to(entity.entity_type):
            raise ValueError(f"規則に無い状態のキーです: {key}（{moid}）")
        if not rule.elements and element != "":
            raise ValueError(f"要素を持たないキーに要素があります: {key}（{moid}）")
        observed.add(key)
    both = observed & (entity.carry_over | entity.cleared)
    if both:
        raise ValueError(
            f"値と持ち越し・消去の両方に入ったキーがあります: {sorted(both)}（{moid}）"
        )
    for key, rule in rules.items():
        if not rule.applies_to(entity.entity_type):
            continue
        if not rule.elements and key not in observed | entity.carry_over | entity.cleared:
            raise ValueError(f"値も持ち越しも消去も無いキーがあります: {key}（{moid}）")


async def apply_entity_states(
    session: AsyncSession,
    vcenter_id: UUID,
    observation: EntityStateObservation,
    rules: Mapping[str, StateKeyRule],
    *,
    reset: bool,
    moids: Collection[str] | None = None,
) -> StateApplyResult:
    """観測した値で今の値を更新し、変化の行を作る。収集の状態の列には触れない。

    ``value_hash`` は要約に置き換える前の値から作る。要約の中身が変わらなくても、
    元の値の変化に気づくためである。

    ``moids`` は保存の範囲。渡したら、範囲の中の対象の行だけを読み、範囲の中で観測に無い対象の
    行を消す（変化の行は書かない）。観測の対象は範囲に入っていなければならない。``reset`` は
    範囲によらず、渡した規則のキーの行をすべて消す（vCenter の入れ替わり）。
    """
    table = InventoryEntityState.__table__
    target = (table.c.vcenter_id == vcenter_id) & table.c.key.in_(list(rules))
    if moids is not None:
        outside = set(observation.entities) - set(moids)
        if outside:
            raise ValueError(f"保存の範囲の外の対象があります: {len(outside)} 件")
    if reset:
        await session.execute(delete(table).where(target))

    columns = (
        table.c.id,
        table.c.moid,
        table.c.key,
        table.c.element,
        table.c.value_hash,
        table.c.format,
        table.c.truncated,
        table.c.verified_at,
        table.c.entity_name,
        table.c.entity_type,
    )
    if moids is None:
        loaded = list(await session.execute(select(*columns).where(target)))
    else:
        loaded = []
        for chunk in batched(sorted(set(moids)), 500):
            loaded.extend(
                await session.execute(select(*columns).where(target, table.c.moid.in_(chunk)))
            )
    existing = {(row.moid, row.key, row.element): row for row in loaded}
    by_entity_key: dict[tuple[str, str], list[Any]] = {}
    for row in existing.values():
        by_entity_key.setdefault((row.moid, row.key), []).append(row)

    started_at = as_utc(observation.started_at)
    observed_at = as_utc(observation.observed_at)
    result = StateApplyResult()
    new_rows: list[dict[str, Any]] = []
    value_updates: list[dict[str, Any]] = []
    verified: list[dict[str, Any]] = []
    refreshed: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    # 値が変わった行。前の値は後でまとめて読む。
    candidates: dict[int, tuple[Any, str, StateValue, StateValue, bool, str, dict[str, Any]]] = {}
    boot_went_back = 0

    for moid, entity in observation.entities.items():
        _check(moid, entity, rules)

    for moid, entity in sorted(observation.entities.items()):
        observed: dict[str, dict[str, StateValue]] = {}
        for (key, element), value in entity.values.items():
            name = element_id(element)
            if name != element:
                value = {**value, "element": element}
            observed.setdefault(key, {})[name] = value

        for key, rule in rules.items():
            if not rule.applies_to(entity.entity_type) or key in entity.carry_over:
                continue
            olds = by_entity_key.get((moid, key), [])
            values = observed.get(key, {})
            gone = [] if key in entity.keep_unseen else [old for old in olds if old.element not in values]
            removed.extend({"row_id": old.id} for old in gone)
            if (
                rule.history
                and rule.removal_summary_over is not None
                and len(gone) > rule.removal_summary_over
            ):
                changes.append(
                    dict(
                        _entity(vcenter_id, moid, entity, gone[0], key, ""),
                        kind="summary",
                        old_value=None,
                        new_value=encode({"removed": len(gone)}),
                        truncated=False,
                        occurred_at=None,
                        **_period(min(gone, key=lambda old: as_utc(old.verified_at)), observed_at),
                    )
                )
                gone = []
            for old in gone:
                if rule.history:
                    changes.append(
                        dict(
                            _entity(vcenter_id, moid, entity, old, key, old.element),
                            kind="removed",
                            _old_id=old.id,
                            new_value=None,
                            occurred_at=None,
                            **_period(old, observed_at),
                        )
                    )
            olds_by_element = {old.element: old for old in olds}
            for element, value in sorted(values.items()):
                old = olds_by_element.get(element)
                digest = rule.digest(value)
                stored, truncated = _fit(rule, value, digest)
                details = _entity(vcenter_id, moid, entity, old, key, element)
                if old is None:
                    new_rows.append(
                        dict(
                            details,
                            format=rule.format,
                            value=stored,
                            value_hash=digest,
                            truncated=truncated,
                            verified_at=started_at,
                        )
                    )
                    continue
                seen = dict(
                    row_id=old.id,
                    verified_at=max(started_at, as_utc(old.verified_at)),
                    entity_type=details["entity_type"],
                    entity_name=details["entity_name"],
                )
                if rule.refresh_value and old.format == rule.format and old.value_hash == digest:
                    # 比べない項目（読み値）だけを新しくする。行の数は verified_at の更新と同じ。
                    refreshed.append(dict(seen, value=stored, truncated=truncated))
                    result.compared[key] += 1
                    continue
                verified.append(seen)
                if old.format != rule.format:
                    # 正規化の版が変わった値は、変化にせず入れ替える。
                    value_updates.append(
                        _value_update(old.id, rule, stored, digest, truncated)
                    )
                    continue
                result.compared[key] += 1
                if old.value_hash == digest:
                    if old.truncated != truncated:
                        value_updates.append(
                            _value_update(old.id, rule, stored, digest, truncated)
                        )
                    continue
                candidates[old.id] = (old, key, value, stored, truncated, digest, details)

    for ids in batched(candidates, 500):
        for row_id, old_value in await session.execute(
            select(table.c.id, table.c.value).where(table.c.id.in_(ids))
        ):
            old, key, value, stored, truncated, digest, details = candidates[row_id]
            rule = rules[key]
            kind = "change"
            occurred_at = None
            if rule.compare == "boot_time":
                before, after = _boot_time(old_value), _boot_time(value)
                if before is not None and after is not None:
                    if abs(after - before) < BOOT_TIME_TOLERANCE:
                        continue
                    if after < before:
                        # 時計の補正などで古くなった。再起動とは扱わず、値だけ入れ替える。
                        boot_went_back += 1
                        value_updates.append(
                            _value_update(row_id, rule, stored, digest, truncated)
                        )
                        continue
                    kind, occurred_at = "reboot", after
            result.changed[key] += 1
            value_updates.append(_value_update(row_id, rule, stored, digest, truncated))
            if not rule.history:
                continue
            old_text, old_cut = _text(old_value)
            new_text, new_cut = _text(stored)
            changes.append(
                dict(
                    details,
                    kind=kind,
                    old_value=old_text,
                    new_value=new_text,
                    truncated=old_cut or new_cut or old.truncated or truncated,
                    occurred_at=occurred_at,
                    **_period(old, observed_at),
                )
            )

    # 消える要素の前の値を読む。
    removed_changes = [change for change in changes if "_old_id" in change]
    if removed_changes:
        wanted = {change["_old_id"]: change for change in removed_changes}
        for ids in batched(wanted, 500):
            for row_id, old_value, old_truncated in await session.execute(
                select(table.c.id, table.c.value, table.c.truncated).where(
                    table.c.id.in_(ids)
                )
            ):
                change = wanted[row_id]
                change["old_value"], cut = _text(old_value)
                change["truncated"] = cut or bool(old_truncated)
        for change in removed_changes:
            del change["_old_id"]

    # 対象そのものが観測から消えた行は、消すだけにする。
    removed.extend(
        {"row_id": row.id}
        for row in existing.values()
        if row.moid not in observation.entities
    )

    by_id = table.c.id == bindparam("row_id")
    if removed:
        await session.execute(delete(table).where(by_id), removed)
    if new_rows:
        await session.execute(insert(table), new_rows)
    if value_updates:
        await session.execute(
            update(table)
            .where(by_id)
            .values(
                {
                    key: bindparam(key)
                    for key in ("format", "value", "value_hash", "truncated")
                }
            ),
            value_updates,
        )
    if verified:
        await session.execute(
            update(table)
            .where(by_id)
            .values(
                {
                    key: bindparam(key)
                    for key in ("verified_at", "entity_type", "entity_name")
                }
            ),
            verified,
        )
    if refreshed:
        await session.execute(
            update(table)
            .where(by_id)
            .values(
                {
                    key: bindparam(key)
                    for key in (
                        "verified_at",
                        "entity_type",
                        "entity_name",
                        "value",
                        "truncated",
                    )
                }
            ),
            refreshed,
        )
    if changes:
        await session.execute(insert(InventoryEntityStateChange.__table__), changes)

    result.warnings.extend(
        f"{key} の状態が比較した {count} 件のうち {result.changed[key]} 件で変わりました。"
        for key, count in sorted(result.compared.items())
        if count >= _WARNING_MIN_COMPARED and result.changed[key] * 2 >= count
    )
    if boot_went_back:
        result.warnings.append(
            f"ホストの起動時刻が前の値より古くなったホストが {boot_went_back} 台ありました。"
        )
    return result


def _entity(
    vcenter_id: UUID,
    moid: str,
    entity: ObservedEntity,
    old: Any,
    key: str,
    element: str,
) -> dict[str, Any]:
    if entity.name is not None:
        name = entity.name
    else:
        name = old.entity_name if old is not None else moid
    return dict(
        vcenter_id=vcenter_id,
        moid=moid,
        entity_type=entity.entity_type,
        entity_name=name,
        key=key,
        element=element,
    )


def _period(old: Any, observed_at: datetime) -> dict[str, datetime]:
    changed_after = as_utc(old.verified_at)
    return dict(changed_after=changed_after, observed_at=max(observed_at, changed_after))


def _value_update(
    row_id: int, rule: StateKeyRule, value: StateValue, digest: str, truncated: bool
) -> dict[str, Any]:
    return dict(
        row_id=row_id,
        format=rule.format,
        value=value,
        value_hash=digest,
        truncated=truncated,
    )


# 要素が前回の半分未満に急に減ったとき、1 回だけ前回の値を持ち越すキーと、印（held）を残す
# 要素の無いキー（応答の欠けで大量の行と removed を作らない。Issue #561 のレビュー 1-3）。
# 2 回続けて同じように減ったら記録する。前回の要素がこの数より少ないときは持ち越さない。
DROP_GUARDED_KEYS: Mapping[str, str] = {
    "host.sensor": "host.sensors",
    "host.hardware_status": "host.sensors",
}
DROP_GUARD_MIN_ELEMENTS = 10
# 要素が 0 件になったとき、1 回だけ前回の値を持ち越すキーと、印（held）を残す要素の無いキー
# （Issue #565 の 2 つ目のレビュー E）。ライセンスの割り当ては数が少ないので、半分未満の規則ではなく
# 0 件だけを見る。応答の一時的な欠けで割り当ての行と removed を作らず、2 回続いたら消す。
ZERO_GUARDED_KEYS: Mapping[str, str] = {
    "vcenter.license": "vcenter.licenses",
}


async def hold_sudden_drops(
    session: AsyncSession, vcenter_id: UUID, observation: EntityStateObservation
) -> None:
    """前回の半分未満に減った要素のキーを、1 回目だけ持ち越しにする（観測を書き換える）。

    印は要素の無いキー（``host.sensors``）の値の ``held``（キーの一覧）に残す。印のあるキーが
    次の回も半分未満なら、そのまま記録する（消えた要素は removed か要約の行になる）。移行は足さない。
    「2 回続けて」は、そのキーを観測できた回の続きで判定する。間にセンサーを読めずに持ち越した回
    （``host.sensors`` も持ち越し）が挟まっても、印は消えずに残る。
    ``ZERO_GUARDED_KEYS``（ライセンスの割り当て）は、半分未満ではなく 0 件になったときに同じ扱いをする
    （印は ``vcenter.licenses`` の ``held``）。
    """
    table = InventoryEntityState.__table__
    guarded = {**DROP_GUARDED_KEYS, **ZERO_GUARDED_KEYS}
    counts = {
        (moid, key): count
        for moid, key, count in await session.execute(
            select(table.c.moid, table.c.key, func.count())
            .where(table.c.vcenter_id == vcenter_id, table.c.key.in_(list(guarded)))
            .group_by(table.c.moid, table.c.key)
        )
    }
    if not counts:
        return
    held_before: dict[str, set[str]] = {}
    for moid, value in await session.execute(
        select(table.c.moid, table.c.value).where(
            table.c.vcenter_id == vcenter_id,
            table.c.key.in_(set(guarded.values())),
        )
    ):
        held = value.get("held") if isinstance(value, dict) else None
        if isinstance(held, list):
            held_before[moid] = {str(key) for key in held}

    hosts: set[str] = set()
    zero_held = False
    for moid, entity in observation.entities.items():
        for key, marker in guarded.items():
            old = counts.get((moid, key), 0)
            zero_rule = key in ZERO_GUARDED_KEYS
            if (
                old < (1 if zero_rule else DROP_GUARD_MIN_ELEMENTS)
                or key in entity.carry_over
                or (marker, "") not in entity.values
            ):
                continue
            elements = [value_key for value_key in entity.values if value_key[0] == key]
            dropped = not elements if zero_rule else len(elements) * 2 < old
            if not dropped or key in held_before.get(moid, set()):
                continue
            for value_key in elements:
                del entity.values[value_key]
            entity.carry_over.add(key)
            summary = entity.values[marker, ""]
            held = summary.get("held")
            entity.values[marker, ""] = {
                **summary,
                "held": sorted({*(held if isinstance(held, list) else []), key}),
            }
            if zero_rule:
                zero_held = True
            else:
                hosts.add(moid)
    if zero_held:
        observation.warnings.append(
            "ライセンスの割り当てが 0 件で返ったため、今回は前回の値を引き継ぎました"
            "（次の回も 0 件なら割り当ての記録を消します）。"
        )
    if hosts:
        observation.warnings.append(
            f"センサーやハードウェアの状態の要素が前回の半分未満に減ったホストが {len(hosts)} 台あり、"
            "今回は前回の値を引き継ぎました（次の回も同じなら記録します）。"
        )


async def read_times(
    session: AsyncSession, vcenter_id: UUID, key: str
) -> dict[str, datetime]:
    """ホストごとに、``key`` を前回読めた時刻（要素の無いキーの行の ``verified_at``）。

    読めなかった回はキーを持ち越す（``verified_at`` が進まない）ので、古い順に読めば、前の回に
    読み切れなかったホストが先になる（Issue #561 のレビュー。移行は足さない）。センサーは
    ``host.sensors``、時刻（Issue #565）は ``host.time`` を使う。
    """
    table = InventoryEntityState.__table__
    rows = await session.execute(
        select(table.c.moid, table.c.verified_at).where(
            table.c.vcenter_id == vcenter_id, table.c.key == key, table.c.element == ""
        )
    )
    return {moid: as_utc(verified_at) for moid, verified_at in rows}


async def sensor_read_times(session: AsyncSession, vcenter_id: UUID) -> dict[str, datetime]:
    """ホストごとに、前回センサーを読めた時刻（``host.sensors`` の行の ``verified_at``）。"""
    return await read_times(session, vcenter_id, "host.sensors")


def ensure_vcenter_entity(observation: EntityStateObservation, name: str | None = None) -> None:
    """vCenter 単位の対象（``ServiceInstance``）が観測に無ければ、全キーの持ち越しで足す。

    ``entities`` に無い対象の行は「見えなくなった対象」として消えるので、モック・停止のときの保存・
    vCenter の読み取りを無効にした回でも、vCenter のキーの行を消さない（計画書 3.5）。``name`` は
    登録した vCenter の名前（名前が無い対象にだけ入れる）。
    """
    entity = observation.entities.get(VCENTER_MOID)
    if entity is None:
        observation.entities[VCENTER_MOID] = ObservedEntity(
            VCENTER_ENTITY_TYPE, name, carry_over=set(VCENTER_KEYS)
        )
    elif entity.name is None and name is not None:
        entity.name = name


async def persist_entity_states(
    session: AsyncSession,
    vcenter_id: UUID,
    observation: EntityStateObservation,
) -> None:
    """VM とホストの状態のジョブの観測を保存し、成功を ``state_*`` の列に記録する。

    ``state_instance_uuid`` が変わったら、このジョブのキーの今の値だけを消してやり直す。
    構成の表と、ほかのジョブのキーの行は消さない。失敗の記録は
    ``services.inventory.record_entity_state_failure`` が行う。vCenter 単位の対象が観測に無ければ、
    持ち越しで足してから保存する（``ensure_vcenter_entity``）。
    """
    ensure_vcenter_entity(observation)
    state = await session.get(InventorySyncState, vcenter_id)
    if state is None:
        state = InventorySyncState(vcenter_id=vcenter_id)
        session.add(state)
    reset = (
        state.state_instance_uuid is not None
        and state.state_instance_uuid != observation.instance_uuid
    )
    if not reset:
        # 別の vCenter の前回の件数とは比べない。
        await hold_sudden_drops(session, vcenter_id, observation)
    result = await apply_entity_states(
        session, vcenter_id, observation, ENTITY_STATE_RULES, reset=reset
    )

    started_at = as_utc(observation.started_at)
    success_at = as_utc(observation.observed_at)
    if state.state_last_success_at is not None:
        success_at = max(success_at, as_utc(state.state_last_success_at))
    if reset or state.state_first_success_at is None:
        state.state_first_success_at = success_at
    state.state_instance_uuid = observation.instance_uuid
    # 最後に成功した観測の読み始め。持ち越しの判定に使うので、成功のときだけ書く。
    state.state_last_started_at = started_at
    state.state_last_success_at = success_at
    state.state_object_count = sum(
        entity.entity_type in COUNTED_ENTITY_TYPES
        for entity in observation.entities.values()
    )

    warnings = [*result.warnings, *observation.warnings]
    if warnings:
        state.state_last_warning = " ".join(warnings)
        state.state_last_warning_at = success_at
