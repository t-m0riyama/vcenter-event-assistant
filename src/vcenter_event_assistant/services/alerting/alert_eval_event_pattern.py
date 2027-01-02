"""障害パターン型アラートルールの評価。

``grouping`` が ``shared`` のルール（Issue #573 の PR F2）も、いつ通知するかは ``host`` のルールと同じ判定
（``_judge``）で、（ルール, パターン, ホスト）の単位（``alert_event_pattern_units``）ごとに決める。同じ評価で
通知する単位を、まとまりの鍵（``{vc}:@cluster/{moid}:{pattern}``・``{vc}:@device/{id}:{pattern}``。まとまらない
単位はホストの鍵）ごとに束ねて 1 通にする。``alert_states`` の行は単位の状態から写すだけで、鍵が入れ替わっても
通知の判定には影響しない（計画書の F2 の決定 4）。
"""

import logging
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TypeVar
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.alert_levels import alert_level_label_ja
from vcenter_event_assistant.db.models import AlertEventPatternUnit, AlertRule, AlertState, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_entity_resolution import (
    ResolvedEntity,
    event_pattern_scope_label,
    resolve_event_pattern_entities,
)
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    EVENT_PATTERN_GROUPINGS,
    AlertEvaluationDeps,
    EventPatternScope,
    as_utc,
    clear_alert_target,
    event_pattern_context_key,
    event_pattern_scope_key,
    parse_event_pattern_context_key,
)
from vcenter_event_assistant.services.alerting.notify_rules import (
    SilentReason,
    close_target_rows,
    configured_webhooks,
    known_targets,
    move_targets,
    opened_targets,
    queue_webhook_only,
    rule_targets,
    silent_close_targets,
    write_assigned,
)
from vcenter_event_assistant.services.event_patterns import grouping as event_grouping
from vcenter_event_assistant.services.event_patterns.catalog import PatternCatalog, read_pattern_catalog
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.group_relations import (
    GroupRelations,
    read_group_relations_safely,
    relations_observation,
)
from vcenter_event_assistant.services.event_patterns.grouping import DetectionGroup, GroupScope, group_detections
from vcenter_event_assistant.services.event_patterns.query import query_event_patterns

logger = logging.getLogger(__name__)
_DEVICE_DETAILS_LIMIT = 10
_HOST_DETAILS_LIMIT = 10

# 判定する状態。host のルールはホストの鍵の行、shared のルールは単位。どちらも同じ列を持つ。
_S = TypeVar("_S", AlertState, AlertEventPatternUnit)


def _should_notify(state: AlertState | AlertEventPatternUnit, now: datetime, cooldown_minutes: int) -> bool:
    """新しい検知に限り呼び、解消済みかクールダウンを過ぎていれば通知する。"""
    return (
        state.state == "resolved"
        or state.last_notified_at is None
        or (now - as_utc(state.last_notified_at)).total_seconds() >= cooldown_minutes * 60
    )


def _judge(
    states: dict[str, _S], by_key: Mapping[str, list[PatternDetection]], create: Callable[[str], _S],
    now: datetime, cooldown: int, resolvable: Callable[[str], bool],
) -> tuple[list[str], int]:
    """ホストの鍵ごとに、発火・再通知・クールダウン中の吸収・無通知の解消を決め、通知する鍵と解消の数を返す。

    ``host`` と ``shared`` のルールが共有する。入力は評価の始めの ``states`` だけで、ほかの鍵の結果は読まない。
    """
    notified: list[str] = []
    for key, matches in by_key.items():
        last_utc = max(match.last_utc for match in matches)
        state = states.get(key)
        if state is None:
            state = states[key] = create(key)
        else:
            if last_utc <= as_utc(state.fired_at):
                continue
            if not _should_notify(state, now, cooldown):
                state.fired_at = last_utc
                continue
        state.state = "firing"
        state.fired_at = last_utc
        state.last_notified_at = now
        state.resolved_at = None
        notified.append(key)

    resolutions = 0
    for key, state in states.items():
        if state.state == "firing" and key not in by_key and resolvable(key):
            state.state = "resolved"
            state.resolved_at = now
            resolutions += 1
    return notified, resolutions


def _device_line(detections: list[PatternDetection]) -> str:
    devices = [
        match.device_id
        for match in sorted(detections, key=lambda d: (d.first_utc, d.event_ids[0]))
        if match.device_id is not None
    ]
    shown = devices[:_DEVICE_DETAILS_LIMIT]
    if len(devices) > _DEVICE_DETAILS_LIMIT:
        shown.append(f"ほかに {len(devices) - _DEVICE_DETAILS_LIMIT} 件")
    unknown = len(detections) - len(devices)
    if unknown:
        shown.append(f"デバイスを特定できません（{unknown} 件）")
    return f"範囲内で検知したデバイス: {'、'.join(shown)}"


def _scope_device_line(detections: Sequence[PatternDetection], relations: GroupRelations) -> str:
    """まとまりの本文のデバイスの行。ホストで修飾される（共通でない）デバイスは、ホストの数だけ並べず件数にする。

    共通かどうかは、まとめ方と同じ（接頭辞の規則と、対応の表でローカルと分かったデバイス。PR G）。対応の表の
    データストアの名前は、本文に入れない（計画書 6 章の PR G の決定）。
    """
    shared: list[str] = []
    local: set[tuple[str, str]] = set()
    unknown = 0
    for match in sorted(detections, key=lambda d: (d.first_utc, d.event_ids[0])):
        if match.device_id is None:
            unknown += 1
            continue
        device = event_grouping.shared_device_id(match, relations.local_devices)
        if device is None:
            local.add((match.entity_moid, match.device_id.lower()))
        elif device not in shared:
            shared.append(device)
    shown = shared[:_DEVICE_DETAILS_LIMIT]
    if len(shared) > _DEVICE_DETAILS_LIMIT:
        shown.append(f"ほかに {len(shared) - _DEVICE_DETAILS_LIMIT} 件")
    if local:
        shown.append(f"ローカルのデバイス {len(local)} 件")
    if unknown:
        shown.append(f"デバイスを特定できません（{unknown} 件）")
    return f"範囲内で検知したデバイス: {'、'.join(shown)}"


def _vcenter_text(vcenter_id: UUID, vcenter_name: str | None) -> str:
    return f"{vcenter_name} ({vcenter_id})" if vcenter_name else str(vcenter_id)


def _details(
    detection: PatternDetection, vcenter_name: str | None, entity_name: str | None,
    detections: list[PatternDetection],
) -> str:
    pattern = detection.pattern
    entity = f"{entity_name} ({detection.entity_moid})" if entity_name else detection.entity_moid
    lines = [
        f"パターン: {pattern.title} ({alert_level_label_ja(pattern.level)})",
        f"対象: {entity}",
        f"vCenter: {_vcenter_text(detection.vcenter_id, vcenter_name)}",
        f"期間: {detection.first_utc.isoformat()} ～ {detection.last_utc.isoformat()}",
        f"件数: {len(detection.event_ids)}",
        f"説明: {pattern.description}",
    ]
    if pattern.subject == "device":
        lines.append(_device_line(detections))
    return "\n".join(lines)


@dataclass(slots=True)
class _Target:
    """``alert_states`` の鍵 1 つ分の今の検知。まとまりの鍵なら ``scope`` があり、同じ鍵の連鎖を合わせる。"""

    scope: EventPatternScope | None
    members: list[PatternDetection]

    def group(self) -> DetectionGroup:
        assert self.scope is not None
        head = self.members[0]
        return DetectionGroup(
            head.pattern, head.vcenter_id, GroupScope(self.scope.kind, self.scope.value), tuple(self.members),
        )


def _resource_label(target: _Target, relations: GroupRelations) -> str:
    assert target.scope is not None
    head = target.members[0]
    scope = target.scope
    cluster_name = relations.cluster_name(head.vcenter_id, scope.value) if scope.kind == "cluster" else None
    hosts = len({m.entity_moid for m in target.members})
    return f"{event_pattern_scope_label(scope, cluster_name)}（ホスト {hosts} 台）"


def _host_names(
    members: Sequence[PatternDetection], entities: dict[tuple[UUID, str], ResolvedEntity], first: set[str],
) -> str:
    """ホストの一覧。その評価で通知と判定したホスト（``first``）を先に並べ、残りで 10 台まで埋める。

    通知と判定したホストが 10 台を超えるときは、超えた分を「ほか n 台」に含める。
    """
    hosts: dict[str, str | None] = {}
    for member in members:
        if member.entity_moid not in hosts:
            entity = entities.get((member.vcenter_id, member.entity_moid))
            hosts[member.entity_moid] = entity.name if entity else member.entity_name
    ordered = sorted(hosts.items(), key=lambda item: item[0] not in first)
    shown = [f"{name} ({moid})" if name else moid for moid, name in ordered[:_HOST_DETAILS_LIMIT]]
    if len(hosts) > _HOST_DETAILS_LIMIT:
        shown.append(f"ほか {len(hosts) - _HOST_DETAILS_LIMIT} 台")
    return "、".join(shown)


def _relations_line(group: DetectionGroup, relations: GroupRelations, stale_after: timedelta) -> str:
    observation = relations_observation(group, relations, stale_after)
    text = observation.observed_at.isoformat() if observation.observed_at is not None else "不明"
    notes = []
    if observation.unobserved_hosts:
        notes.append(f"{observation.unobserved_hosts} 台は保持期間の境目のため観測の時刻が分かりません")
    elif observation.status == "stale":
        notes.append("観測の間隔より古い可能性があります")
    return f"関係の時刻: {text}" + (f"（{'。'.join(notes)}）" if notes else "")


def _shared_details(
    target: _Target, label: str, vcenter_name: str | None,
    entities: dict[tuple[UUID, str], ResolvedEntity], relations: GroupRelations,
    stale_after: timedelta, lookback_hours: int, notified_hosts: set[str],
) -> str:
    group = target.group()
    pattern = group.pattern
    kind = group.scope.kind
    lines = [
        f"パターン: {pattern.title} ({alert_level_label_ja(pattern.level)})",
        f"対象: {label}",
        f"ホスト: {_host_names(group.members, entities, notified_hosts)}",
        f"vCenter: {_vcenter_text(group.vcenter_id, vcenter_name)}",
        f"期間: {group.first_utc.isoformat()} ～ {group.last_utc.isoformat()}",
        f"件数: {group.event_count}",
    ]
    if kind == "cluster":
        lines.append(_relations_line(group, relations, stale_after))
    lines += [f"評価の範囲: 直近 {lookback_hours} 時間の検知", f"説明: {pattern.description}"]
    if pattern.subject == "device" and kind == "cluster":
        lines.append(_scope_device_line(group.members, relations))
    return "\n".join(lines)


def _copy_state(source: AlertState | AlertEventPatternUnit, target: AlertState | AlertEventPatternUnit) -> None:
    target.state = source.state
    target.fired_at = source.fired_at
    target.resolved_at = source.resolved_at
    target.last_notified_at = source.last_notified_at


def _is_host_key(key: str) -> bool:
    parsed = parse_event_pattern_context_key(key)
    return parsed is not None and not parsed[1].startswith("@")


@dataclass(frozen=True)
class _WebhookOnly:
    """メールには送らず、Webhook にだけ伝える行の変化（``row`` の今の状態）。"""

    row: AlertState
    webhooks: list[str]
    reason: SilentReason


class _Openings:
    """発火を知らせた先（``open_targets``）と、Webhook にだけ伝える変化を、評価の前後の差から決める（計画書 2.6）。

    発火中の単位が別の鍵の行へ移るときは、開いている先を引き継ぐ（「鍵が移っただけのとき」）。変えるたびに登録せず、最後の
    状態で 1 回だけ決める。同じ評価で、移った行を再通知するか解消することがあり、途中で登録すると、同じ Webhook に発火が
    2 件届くか、発火を知らない鍵の解消が届く。行を変える前に作る。
    """

    def __init__(
        self, deps: AlertEvaluationDeps, rule: AlertRule, states: Mapping[str, AlertState],
        reason: Callable[[str], SilentReason],
    ) -> None:
        self._configured = configured_webhooks(deps)
        self._told = opened_targets([], rule_targets(rule), configured=self._configured) or []
        self._reason = reason
        self._before = {key: (row.state == "firing", known_targets(row)) for key, row in states.items()}
        self._moves: list[tuple[str | None, str]] = []

    def move(self, source: str | None, key: str) -> None:
        """``source`` の行に写していた発火中の単位を、``key`` の行に写した。"""
        if source != key:
            self._moves.append((source, key))

    def settle(self, states: Mapping[str, AlertState], notified: Collection[str]) -> list[_WebhookOnly]:
        """行の ``open_targets`` を書き、Webhook にだけ伝える変化を、発火・解消の順に返す。

        ``notified`` は、普通の通知を送る行の鍵。その通知を送る先には、ここからは送らない。代入するだけで、問い合わせない。
        """
        arriving: defaultdict[str, list[str]] = defaultdict(list)
        leaving: defaultdict[str, list[str]] = defaultdict(list)
        for source, key in self._moves:
            # 元の行が無ければ、ルールの通知先に知らせたものとして扱う（単位が発火したときは、必ず知らせている）。
            _, opened = self._before.get(source or "", (True, self._told))
            arriving[key] += [name for name in opened if name not in arriving[key]]
            if source is not None:
                leaving[source].append(key)
        fired: list[_WebhookOnly] = []
        closed: list[_WebhookOnly] = []
        for key, row in states.items():
            was_firing, before = self._before.get(key, (False, []))
            if row.state == "firing" and (key in notified or key in arriving):
                opened = opened_targets(before, self._told if key in notified else [], configured=self._configured)
                webhooks, row.open_targets = move_targets(arriving.get(key), opened, configured=self._configured)
                if webhooks:
                    fired.append(_WebhookOnly(row, webhooks, "moved"))
            elif row.state == "resolved" and (was_firing or key in leaving or key in arriving):
                webhooks, remaining = silent_close_targets(before, configured=self._configured, moved=key in leaving)
                # 移ってきて、同じ評価で解消した行。Webhook はこの鍵の発火を知らないので、メールだけを引き継ぐ。
                row.open_targets = opened_targets(remaining, arriving.get(key, []), configured=())
                if webhooks:
                    closed.append(_WebhookOnly(row, webhooks, self._closed_reason(key, leaving.get(key, []), states)))
        return fired + closed

    def _closed_reason(self, key: str, successors: Sequence[str], states: Mapping[str, AlertState]) -> SilentReason:
        """移った先も同じ評価で解消していれば、続きが無いので ``moved`` にしない。"""
        if any(states[successor].state == "firing" for successor in successors):
            return "moved"
        return self._reason(successors[0] if successors else key)


async def _restore_host_rows(
    session: AsyncSession, rule: AlertRule, states: dict[str, AlertState], now: datetime, openings: _Openings,
) -> tuple[int, set[str]]:
    """``shared`` から ``host`` に戻したルールの単位を、ホストの鍵の行に戻して消す（送り直さない）。

    発火中のまとまりの行は、通知せずに解消する（単位はホストの鍵の行に移した）。打ち切りで評価できないパターンの
    行も解消する（ホストの鍵の行と、まとまりの行の両方が発火中のまま残らない）。解消した行の数と、消した単位に
    当たる行の鍵（版を進める）を返す。
    """
    units = (await session.scalars(select(AlertEventPatternUnit).where(AlertEventPatternUnit.rule_id == rule.id))).all()
    # ここから ``write_assigned`` までは、代入するだけで、問い合わせも flush もしない。
    touched: set[str] = set()
    resolved = 0
    for key, row in states.items():
        if row.state == "firing" and not _is_host_key(key):
            row.state = "resolved"
            row.resolved_at = now
            resolved += 1
    for unit in units:
        row = states.get(unit.context_key)
        if row is None:
            row = states[unit.context_key] = AlertState(rule_id=rule.id, context_key=unit.context_key)
        if unit.state == "firing":
            openings.move(unit.group_key, unit.context_key)
        _copy_state(unit, row)
        row.resource_label = None
        # 守り。単位を消すので、手動の解消がその単位を引く行の版を進める。今は、手動の解消が行を先に書くので、これが
        # 無くても、解消した行を発火に戻すことも、消えた単位を書くことも起きない（結果を変えるテストは無い）。
        touched |= {key for key in (unit.context_key, unit.group_key) if key is not None}
        await session.delete(unit)
    return resolved, touched


async def _read_units(
    session: AsyncSession, rule: AlertRule, states: dict[str, AlertState],
) -> dict[str, AlertEventPatternUnit]:
    """単位を読む。無い単位は、``host`` のルールだったときのホストの鍵の行から起こす（送り直さない）。

    起こした単位は、元のホストの鍵の行に写したことにする。打ち切りで検知が無いパターンは鍵を割り当て直さないので、
    この行が発火中のまま残り、その手動の解消が単位に届くようにする。対象を列に持つ行は、鍵の形が同じでも
    障害パターンの行ではない（種類を変えたルールに残った行）ので、起こさない。
    """
    units = {
        unit.context_key: unit
        for unit in await session.scalars(
            select(AlertEventPatternUnit).where(AlertEventPatternUnit.rule_id == rule.id)
        )
    }
    for key, row in states.items():
        if row.vcenter_id is None and key not in units and _is_host_key(key) and row.state in ("firing", "resolved"):
            unit = units[key] = AlertEventPatternUnit(rule_id=rule.id, context_key=key, group_key=key)
            _copy_state(row, unit)
            session.add(unit)
    return units


def _clear_reused_rows(states: Mapping[str, AlertState]) -> None:
    """評価の最初に閉じた、対象を列に持つ行のうち、この評価が同じ鍵で発火させたもの。"""
    for row in states.values():
        if row.state == "firing":
            clear_alert_target(row)


def _targets(
    detections: list[PatternDetection], relations: GroupRelations,
) -> tuple[dict[str, _Target], dict[str, str]]:
    """まとまりの鍵ごとの今の検知と、単位（ホストの鍵）を写す鍵。

    ホストが複数のまとまりに入るときは、その単位の最も新しい検知のまとまり（同じ時刻なら鍵の大きいほう）に写す。
    通知の判定は 1 つの鍵にだけ写す（本文のメンバーの一覧には、その鍵の今の検知のホストが全部出るので、同じ
    評価の 2 通の両方の本文に出ることはある）。
    """
    targets: dict[str, _Target] = {}
    newest: dict[str, tuple[datetime, str]] = {}
    for row in group_detections(detections, relations.clusters, relations.local_devices):
        scope: EventPatternScope | None
        if isinstance(row, DetectionGroup):
            scope = EventPatternScope(row.scope.kind, row.scope.value)
            key = event_pattern_scope_key(row.vcenter_id, scope, row.pattern.id)
            members = list(row.members)
        else:
            scope = None
            key = event_pattern_context_key(row.vcenter_id, row.entity_moid, row.pattern.id)
            members = [row]
        targets.setdefault(key, _Target(scope, [])).members.extend(members)
        for member in members:
            unit_key = event_pattern_context_key(member.vcenter_id, member.entity_moid, member.pattern.id)
            candidate = (member.last_utc, key)
            if unit_key not in newest or candidate > newest[unit_key]:
                newest[unit_key] = candidate
    return targets, {unit_key: key for unit_key, (_, key) in newest.items()}


def _map_rows(
    rule: AlertRule, states: dict[str, AlertState], units: dict[str, AlertEventPatternUnit],
    owner: dict[str, str], now: datetime, resolvable: Callable[[str], bool], continuing: Collection[str],
    openings: _Openings,
) -> dict[str, list[AlertEventPatternUnit]]:
    """単位の状態を ``alert_states`` の行に写す（送らない）。鍵ごとに、写した単位を返す。

    ``continuing`` は、この評価の前から発火していた単位（新しく発火した単位は、鍵が違っても移動ではない）。
    """
    assigned: defaultdict[str, list[AlertEventPatternUnit]] = defaultdict(list)
    # 書き換える前の鍵。発火中の単位が、どの行から移ってきたかが分かる。
    sources = {unit_key: units[unit_key].group_key for unit_key in owner}
    for unit_key, key in owner.items():
        units[unit_key].group_key = key
        assigned[key].append(units[unit_key])
    for key, members in assigned.items():
        firing = [unit for unit in members if unit.state == "firing"]
        row = states.get(key)
        if not firing:
            if row is not None and row.state == "firing":
                row.state = "resolved"
                row.resolved_at = now
            continue
        if row is None:
            row = states[key] = AlertState(rule_id=rule.id, context_key=key)
        for unit in firing:
            if unit.context_key in continuing:
                openings.move(sources[unit.context_key], key)
        notified = [as_utc(unit.last_notified_at) for unit in firing if unit.last_notified_at is not None]
        fired_at = max(as_utc(unit.fired_at) for unit in firing)
        # 発火中の行の fired_at は減らさない（単位が抜けても、概要の並び〔fired_at の新しい順〕が戻らない）。
        if row.state == "firing" and row.fired_at is not None:
            fired_at = max(fired_at, as_utc(row.fired_at))
        row.state = "firing"
        row.fired_at = fired_at
        row.last_notified_at = max(notified) if notified else None
        row.resolved_at = None
    for key, row in states.items():
        if row.state == "firing" and key not in assigned and resolvable(key):
            row.state = "resolved"
            row.resolved_at = now
    return assigned


async def _shared_catalog(deps: AlertEvaluationDeps, session: AsyncSession) -> PatternCatalog:
    """定義の一覧。1 回の評価の全ルールで同じものを使う。読めなければ例外のままにし、発火中のアラートを解消しない。"""
    if "pattern_catalog" not in deps.shared:
        deps.shared["pattern_catalog"] = await read_pattern_catalog(session)
    return deps.shared["pattern_catalog"]


async def evaluate_event_pattern_rule(
    deps: AlertEvaluationDeps, rule: AlertRule,
) -> tuple[int, int]:
    """検知の最新時刻を追い、発火・再通知・無通知の解消を保存する。"""
    pattern_ids = rule.config.get("pattern_ids", [])
    cooldown = rule.config.get("cooldown_minutes", 10)
    grouping = rule.config.get("grouping", "host")
    if (
        not isinstance(pattern_ids, list)
        or any(not isinstance(item, str) for item in pattern_ids)
        or type(cooldown) is not int
        or cooldown < 1
        or not isinstance(grouping, str)
        or grouping not in EVENT_PATTERN_GROUPINGS
    ):
        logger.warning("event_pattern rule=%s id=%s: invalid config", rule.name, rule.id)
        return 0, 0

    requested = set(pattern_ids)
    now = datetime.now(timezone.utc)
    lookback_hours = deps.settings.alert_event_eval_lookback_hours
    window_start = now - timedelta(hours=lookback_hours)
    async with session_scope(settings=deps.settings) as session:
        catalog = await _shared_catalog(deps, session)
        patterns = [p for p in catalog.active if not requested or p.id in requested]
        selected = {p.id for p in patterns}
        for pattern_id in sorted(requested - selected):
            logger.warning("event_pattern rule=%s id=%s: unknown pattern %s", rule.name, rule.id, pattern_id)
        # 「起きていない」は、まだ評価しない（Issue #575 の PR D1 で足す）。判定していない鍵として、解消もしない。
        unjudged = {p.id for p in patterns if p.kind == "absence"}
        found = await query_event_patterns(
            session, window_start, now, vcenter_id=None, entity_moid=None,
            patterns=[p for p in patterns if p.id not in unjudged],
        )
        detections = found.detections
        for pattern_id in found.omitted:
            logger.warning("event_pattern rule=%s id=%s: row limit exceeded for %s", rule.name, rule.id, pattern_id)
        evaluated = selected.difference(found.omitted, unjudged)

        def resolvable(key: str) -> bool:
            parsed = parse_event_pattern_context_key(key)
            if parsed is None:
                return False
            return parsed[2] in evaluated or bool(requested and parsed[2] not in requested)

        def closed_reason(key: str) -> SilentReason:
            parsed = parse_event_pattern_context_key(key)
            known = parsed is not None and parsed[2] in selected
            return "quiet" if known and (grouping == "shared" or _is_host_key(key)) else "out_of_scope"

        by_key: defaultdict[str, list[PatternDetection]] = defaultdict(list)
        for detection in detections:
            key = event_pattern_context_key(detection.vcenter_id, detection.entity_moid, detection.pattern.id)
            by_key[key].append(detection)

        states = {
            state.context_key: state
            for state in await session.scalars(select(AlertState).where(AlertState.rule_id == rule.id))
        }
        closed = await close_target_rows(deps, session, rule, states)
        openings = _Openings(deps, rule, states, closed_reason)
        if grouping == "shared":
            firings, resolutions = await _evaluate_shared(
                deps, session, rule, states, by_key, detections, now, cooldown, resolvable, openings,
            )
            await deps.persist_pending(session)
            return firings, resolutions + closed

        restored, touched = await _restore_host_rows(session, rule, states, now, openings)
        notified, resolutions = _judge(
            states, by_key, lambda key: AlertState(rule_id=rule.id, context_key=key), now, cooldown, resolvable,
        )
        changes = openings.settle(states, set(notified))
        _clear_reused_rows(states)
        await write_assigned(session, states.values(), touched=touched)
        moved = [change.row.context_key for change in changes if change.row.context_key in by_key]
        shown = list(dict.fromkeys([*notified, *moved]))
        contexts: dict[str, dict[str, str]] = {}
        if shown:
            notifications = [(states[key], max(by_key[key], key=lambda match: match.last_utc)) for key in shown]
            vcenter_ids = {detection.vcenter_id for _, detection in notifications}
            rows = await session.execute(select(VCenter.id, VCenter.name).where(VCenter.id.in_(vcenter_ids)))
            names = {row.id: row.name for row in rows}
            entities = await resolve_event_pattern_entities(session, shown)
            for state, detection in notifications:
                entity = entities.get((detection.vcenter_id, detection.entity_moid))
                entity_name = entity.name if entity else detection.entity_name
                details = _details(
                    detection, names.get(detection.vcenter_id), entity_name, by_key[state.context_key],
                )
                contexts[state.context_key] = {"details": details}
        for key in notified:
            deps.queue_notify(rule, states[key], contexts[key], targets=rule_targets(rule))
        await _queue_changes(deps, session, rule, changes, contexts)
        await deps.persist_pending(session)

    return len(notified), resolutions + restored + closed


async def _evaluate_shared(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, states: dict[str, AlertState],
    by_key: Mapping[str, list[PatternDetection]], detections: list[PatternDetection],
    now: datetime, cooldown: int, resolvable: Callable[[str], bool], openings: _Openings,
) -> tuple[int, int]:
    """単位ごとに host のルールと同じ判定をし、通知する単位を、写した鍵ごとに 1 通に束ねる。"""
    # 読み取りが例外でも、まとめ方が粗くなるだけで、ホストごとの判定で通知する（データストアの名前は読まない）。
    # セーブポイントを使い、そこで flush するので、単位を変える前に読む。
    relations = await read_group_relations_safely(session, detections, context="障害パターンのアラート")
    units = await _read_units(session, rule, states)
    # ここから ``write_assigned`` までは、代入するだけで、問い合わせも flush もしない。

    def new_unit(key: str) -> AlertEventPatternUnit:
        unit = AlertEventPatternUnit(rule_id=rule.id, context_key=key)
        session.add(unit)
        return unit

    continuing = {key for key, unit in units.items() if unit.state == "firing"}
    notified, resolutions = _judge(units, by_key, new_unit, now, cooldown, resolvable)
    targets, owner = _targets(detections, relations)
    before = {key: unit.group_key for key, unit in units.items()}
    done = set(notified)
    assigned = _map_rows(rule, states, units, owner, now, resolvable, continuing, openings)
    sends = [key for key, members in assigned.items() if any(unit.context_key in done for unit in members)]
    changes = openings.settle(states, sends)
    _clear_reused_rows(states)
    for key, target in targets.items():
        if target.scope is not None and key in states:
            states[key].resource_label = _resource_label(target, relations)
    # 単位だけが変わる評価でも、手動の解消が単位を引く行の版を進める（読み直させる）。
    touched = {
        key for unit_key, unit in units.items() if unit.id is None or session.is_modified(unit)
        for key in (unit_key, before[unit_key], unit.group_key) if key is not None
    }
    await write_assigned(session, states.values(), touched=touched)

    # 普通の通知と、Webhook にだけ伝える発火が、同じ行に付くことがある。
    shown = list(dict.fromkeys([*sends, *(change.row.context_key for change in changes if change.row.state == "firing")]))
    contexts: dict[str, dict[str, str]] = {}
    if not shown:
        await _queue_changes(deps, session, rule, changes, contexts)
        return 0, resolutions
    vcenter_ids = {targets[key].members[0].vcenter_id for key in shown}
    rows = await session.execute(select(VCenter.id, VCenter.name).where(VCenter.id.in_(vcenter_ids)))
    names = {row.id: row.name for row in rows}
    entity_keys = shown + [
        event_pattern_context_key(m.vcenter_id, m.entity_moid, m.pattern.id)
        for key in shown if targets[key].scope is not None for m in targets[key].members
    ]
    entities = await resolve_event_pattern_entities(session, entity_keys)
    stale_after = timedelta(seconds=2 * deps.settings.inventory_sync_interval_seconds)
    for key in shown:
        target = targets[key]
        vcenter_name = names.get(target.members[0].vcenter_id)
        if target.scope is not None:
            label = _resource_label(target, relations)
            notified_hosts = {
                parsed[1] for unit in assigned[key] if unit.context_key in done
                if (parsed := parse_event_pattern_context_key(unit.context_key)) is not None
            }
            details = _shared_details(
                target, label, vcenter_name, entities, relations, stale_after,
                deps.settings.alert_event_eval_lookback_hours, notified_hosts,
            )
            contexts[key] = {"details": details, "resource_label": label}
            continue
        # まとまらない単位は、host のルールと同じ本文（そのホストの範囲の検知すべて）。
        detection = max(by_key[key], key=lambda match: match.last_utc)
        entity = entities.get((detection.vcenter_id, detection.entity_moid))
        entity_name = entity.name if entity else detection.entity_name
        contexts[key] = {"details": _details(detection, vcenter_name, entity_name, by_key[key])}
    for key in sends:
        deps.queue_notify(rule, states[key], contexts[key], targets=rule_targets(rule))
    await _queue_changes(deps, session, rule, changes, contexts)
    return len(sends), resolutions


async def _queue_changes(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, changes: Sequence[_WebhookOnly],
    contexts: Mapping[str, Mapping[str, str]],
) -> None:
    """``changes`` を Webhook にだけ伝える。移った先の発火には、普通の通知と同じ本文（``contexts``）を付ける。"""
    known = (await _shared_catalog(deps, session)).known
    others = [change.row.context_key for change in changes if change.row.context_key not in contexts]
    entities = await resolve_event_pattern_entities(session, others) if others else {}
    for change in changes:
        key = change.row.context_key
        if (context := contexts.get(key)) is not None:
            lines = [context["details"]]
        else:
            # 解消した行と、打ち切りで今の検知が無い行。
            lines = []
            if (parsed := parse_event_pattern_context_key(key)) is not None:
                vcenter_id, moid, pattern_id = parsed
                pattern = known.get(pattern_id)
                title = pattern.title if pattern is not None else pattern_id
                entity = entities.get((vcenter_id, moid))
                name = f"{entity.name} ({moid})" if entity is not None and entity.name else moid
                lines = [f"パターン: {title}", f"対象: {change.row.resource_label or name}"]
        queue_webhook_only(
            deps, rule, change.row, change.webhooks, reason=change.reason, lines=lines, extra_context=context,
        )
