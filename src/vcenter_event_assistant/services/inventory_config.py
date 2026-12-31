"""構成の今の値と差分を同じトランザクションで更新する。"""

from collections import Counter
from collections.abc import Set
from dataclasses import asdict, dataclass
from itertools import batched
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.config_values import (
    DVS_CATEGORIES,
    FORMATS,
    ConfigValue,
    diff_config,
    value_hash,
)
from vcenter_event_assistant.collectors.dvs_config import (
    DVS_PORTGROUP_TYPE,
    DvsObjectsGone,
    DvsObservation,
    DvsReadMissing,
)
from vcenter_event_assistant.collectors.inventory import InventoryObservation
from vcenter_event_assistant.collectors.inventory_config import (
    ConfigBaseline,
    ConfigObservation,
)
from vcenter_event_assistant.db.models import (
    InventoryConfigDiff,
    InventoryConfigState,
    InventorySyncState,
)


async def config_baselines(
    session: AsyncSession, vcenter_id: UUID
) -> tuple[str | None, dict[str, ConfigBaseline]]:
    state = await session.get(InventorySyncState, vcenter_id)
    if state is None or state.config_instance_uuid is None:
        return None, {}
    rows = await session.execute(
        select(
            InventoryConfigState.moid,
            InventoryConfigState.change_version,
            InventoryConfigState.format,
            InventoryConfigState.verified_at,
        ).where(
            InventoryConfigState.vcenter_id == vcenter_id,
            InventoryConfigState.category == "vm_config",
        )
    )
    return state.config_instance_uuid, {
        moid: ConfigBaseline(change_version, format_, as_utc(verified_at))
        for moid, change_version, format_, verified_at in rows
    }


@dataclass(frozen=True, slots=True)
class _Saved:
    """種類ごとの、比較した数・変わった数・消した行の数。"""

    compared: Counter[str]
    changed: Counter[str]
    removed: Counter[str]

    def warnings(self) -> list[str]:
        return [
            f"{category} の構成が比較した {count} 件のうち {self.changed[category]} 件で変わりました。"
            for category, count in sorted(self.compared.items())
            if count >= 20 and self.changed[category] * 2 >= count
        ]


async def _sync_state(session: AsyncSession, vcenter_id: UUID) -> InventorySyncState:
    state = await session.get(InventorySyncState, vcenter_id)
    if state is None:
        state = InventorySyncState(vcenter_id=vcenter_id)
        session.add(state)
    return state


async def _save_values(
    session: AsyncSession,
    vcenter_id: UUID,
    observation: ConfigObservation,
    categories: Set[str],
    *,
    reset: bool,
) -> _Saved:
    """``categories`` の行だけを、観測に合わせて更新する。ほかの種類の行は読みも消しもしない。

    ``reset`` なら先にすべて消す。``observation.objects`` に無い対象の行は消す。成否の列は呼び出し元が書く。
    """
    table = InventoryConfigState.__table__
    target = (table.c.vcenter_id == vcenter_id) & table.c.category.in_(sorted(categories))
    if reset:
        await session.execute(delete(table).where(target))

    existing = {
        (row.moid, row.category): row
        for row in await session.execute(
            select(
                table.c.id,
                table.c.moid,
                table.c.category,
                table.c.value_hash,
                table.c.format,
                table.c.change_version,
                table.c.verified_at,
                table.c.entity_name,
                table.c.entity_type,
            ).where(target)
        )
    }
    started_at = as_utc(observation.started_at)
    observed_at = as_utc(observation.observed_at)
    compared: Counter[str] = Counter()
    changed: Counter[str] = Counter()
    new_rows = []
    value_updates = []
    verified = []
    changed_values: dict[int, tuple[ConfigValue, dict[str, Any]]] = {}

    readable = observation.values.keys() | {
        (moid, "vm_config") for moid in observation.unchanged_vms
    }
    for moid, category in sorted(readable):
        key = moid, category
        if key in observation.carry_over or (
            category == "vm_config"
            and (moid in observation.deferred_vms or moid in observation.unread_vms)
        ):
            continue
        old = existing.get(key)
        obj = observation.objects[moid]
        name = obj.name if obj.name is not None else (old.entity_name if old else moid)
        format_ = FORMATS[category]
        value = observation.values.get(key)
        version = (
            observation.change_versions.get(moid) if category == "vm_config" else None
        )

        if value is None:
            # 近道は、同じ vCenter の同じ版・世代の行にだけ使える。
            if old is None or old.format != format_ or old.change_version != version:
                continue
            compared[category] += 1
        else:
            digest = value_hash(value)
            if old is None:
                new_rows.append(
                    dict(
                        vcenter_id=vcenter_id,
                        moid=moid,
                        category=category,
                        entity_type=obj.entity_type,
                        entity_name=name,
                        format=format_,
                        value=value,
                        value_hash=digest,
                        change_version=version,
                        verified_at=started_at,
                    )
                )
                continue
            if old.format == format_:
                compared[category] += 1
                if old.value_hash != digest:
                    changed[category] += 1
                    changed_after = as_utc(old.verified_at)
                    changed_values[old.id] = (
                        value,
                        dict(
                            vcenter_id=vcenter_id,
                            moid=moid,
                            category=category,
                            entity_type=obj.entity_type,
                            entity_name=name,
                            changed_after=changed_after,
                            observed_at=max(observed_at, changed_after),
                        ),
                    )
            if (
                old.format != format_
                or old.value_hash != digest
                or old.change_version != version
            ):
                value_updates.append(
                    dict(
                        row_id=old.id,
                        format=format_,
                        value_hash=digest,
                        value=value,
                        change_version=version,
                    )
                )

        verified.append(
            dict(
                row_id=old.id,
                verified_at=max(started_at, as_utc(old.verified_at)),
                entity_type=obj.entity_type,
                entity_name=name,
            )
        )

    diffs: list[dict[str, Any]] = []
    for ids in batched(changed_values, 500):
        old_values = await session.execute(
            select(table.c.id, table.c.value).where(table.c.id.in_(ids))
        )
        for row_id, old_value in old_values:
            value, details = changed_values[row_id]
            diffs.extend(
                {**details, **asdict(diff)}
                for diff in diff_config(details["category"], old_value, value)
            )

    gone = [row for row in existing.values() if row.moid not in observation.objects]
    by_id = table.c.id == bindparam("row_id")
    if gone:
        await session.execute(
            delete(table).where(by_id), [{"row_id": row.id} for row in gone]
        )
    if new_rows:
        await session.execute(insert(table), new_rows)
    if value_updates:
        await session.execute(
            update(table)
            .where(by_id)
            .values(
                {
                    key: bindparam(key)
                    for key in ("format", "value_hash", "value", "change_version")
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
    if diffs:
        await session.execute(insert(InventoryConfigDiff.__table__), diffs)
    return _Saved(compared, changed, Counter(row.category for row in gone))


async def persist_inventory_config(
    session: AsyncSession,
    vcenter_id: UUID,
    observation: ConfigObservation,
) -> None:
    """ホスト・クラスタ・VM の構成を保存し、成功を ``config_*`` の列に残す。"""
    state = await _sync_state(session, vcenter_id)
    reset = (
        state.config_instance_uuid is not None
        and state.config_instance_uuid != observation.instance_uuid
    )
    saved = await _save_values(
        session, vcenter_id, observation, FORMATS.keys() - DVS_CATEGORIES, reset=reset
    )
    success_at = as_utc(observation.observed_at)
    if state.config_last_success_at is not None:
        success_at = max(success_at, as_utc(state.config_last_success_at))
    if reset or state.config_first_success_at is None:
        state.config_first_success_at = success_at
    state.config_instance_uuid = observation.instance_uuid
    state.config_last_started_at = as_utc(observation.started_at)
    state.config_last_success_at = success_at
    state.config_object_count = len(observation.objects)
    state.config_deferred_count = len(observation.deferred_vms)

    warnings = saved.warnings()
    warnings.extend(
        f"{category} の構成に同じ名前の要素がありました。"
        for category in sorted(observation.duplicate_categories)
    )
    unread = observation.unread_vms - observation.removed_vms
    if unread:
        warnings.append(f"段 2 で構成を読めなかった VM が {len(unread)} 台ありました。")
    if warnings:
        state.config_last_warning = " ".join(warnings)
        state.config_last_warning_at = success_at


async def dvs_config_recorded(session: AsyncSession, vcenter_id: UUID) -> tuple[bool, bool]:
    """分散スイッチの、保存済みの行があるかと、1 度でも読めたか。"""
    row = InventoryConfigState
    stored = await session.scalar(
        select(row.id).where(row.vcenter_id == vcenter_id, row.category.in_(DVS_CATEGORIES)).limit(1)
    )
    state = await session.get(InventorySyncState, vcenter_id)
    return stored is not None, state is not None and state.config_dvs_first_success_at is not None


async def persist_dvs_config(
    session: AsyncSession, vcenter_id: UUID, relations: InventoryObservation, read: DvsObservation
) -> Exception | None:
    """分散スイッチの構成を保存し、成功を ``config_dvs_*`` の列に残す（Issue #567 の計画書 2.1・2.3）。

    失敗として記録する回は、その例外を返す（投げると ``config_dvs_empty_held`` も巻き戻る）。その回は、
    行と成功の列を動かさない。
    """
    state = await _sync_state(session, vcenter_id)
    # 列が空なのに行が残るのは、移行を戻してもう一度上げたとき。その間のことは分からないので、やり直す。
    reset = state.config_dvs_instance_uuid != read.instance_uuid
    row = InventoryConfigState
    stored = set() if reset else set(await session.scalars(
        select(row.category).distinct().where(row.vcenter_id == vcenter_id, row.category.in_(DVS_CATEGORIES))
    ))
    # 前回は行があったのに、1 つも返らなかった種類。
    missing = stored - {category for _, category in read.values.keys() | read.carry_over}
    held = set((state.config_dvs_empty_held or "").split(","))
    # 関係の観測には見えて、ここに無い分散ポートグループも、読めなかった対象として前回の値を残す。
    unreported = {
        moid: obj
        for moid, obj in relations.objects.items()
        if obj.entity_type == DVS_PORTGROUP_TYPE and moid not in read.objects
    }
    carried = read.carry_over | {(moid, "dvs_portgroup") for moid in unreported}
    if carried and not read.values:
        state.config_dvs_empty_held = ",".join(sorted(held & missing)) or None
        return DvsReadMissing(len(carried))
    state.config_dvs_empty_held = ",".join(sorted(missing)) or None
    if missing - held:
        return DvsObjectsGone()

    objects = unreported | read.objects
    saved = await _save_values(
        session,
        vcenter_id,
        ConfigObservation(
            read.instance_uuid, read.started_at, read.observed_at, "",
            objects=objects, values=read.values, carry_over=carried,
        ),
        DVS_CATEGORIES,
        reset=reset,
    )
    success_at = as_utc(read.observed_at)
    if state.config_dvs_last_success_at is not None:
        success_at = max(success_at, as_utc(state.config_dvs_last_success_at))
    if reset or not stored:
        # 前の版に戻していた間に行が消えたときも、始まりをやり直す。
        state.config_dvs_first_success_at = success_at if read.values else None
    state.config_dvs_instance_uuid = read.instance_uuid
    state.config_dvs_last_started_at = as_utc(read.started_at)
    state.config_dvs_last_success_at = success_at
    state.config_dvs_object_count = len(objects)

    warnings = saved.warnings()
    if removed := sum(saved.removed[category] for category in missing):
        warnings.append(
            f"前回あった分散スイッチか分散ポートグループが 2 回続けて返らなかったため、{removed} 件の記録を消しました。"
        )
    if carried:
        warnings.append(
            f"値を読めなかった対象が {len(carried)} 件ありました（うち知らない型が {len(read.unknown_types)} 件）。"
            "前回の値があれば残しています。"
        )
    if warnings:
        state.config_dvs_last_warning = " ".join(warnings)
        state.config_dvs_last_warning_at = success_at
    return None
