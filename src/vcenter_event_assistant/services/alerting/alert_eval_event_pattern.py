"""障害パターン型アラートルールの評価。

``grouping`` が ``shared`` のルール（Issue #573 の PR F2）は、相異なるホストが 2 台以上のまとまりを、共通の対象の
鍵（``{vc}:@cluster/{moid}:{pattern}``・``{vc}:@device/{id}:{pattern}``）で 1 件の通知にする。それ以外の検知と、
既定（``host``）のルールの検知は、今までどおりホストの鍵で通知する。鍵が入れ替わるときの引き継ぎの規則は
``event_pattern_members`` と計画書 4.2、6 章の F2 の決定 3・4（P1〜P3）のとおり。
"""

import logging
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.alert_levels import alert_level_label_ja
from vcenter_event_assistant.db.models import AlertRule, AlertState, VCenter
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
    event_pattern_context_key,
    event_pattern_scope_key,
    parse_event_pattern_context_key,
)
from vcenter_event_assistant.services.alerting.event_pattern_members import (
    Coverage,
    borrowed_coverage,
    encode_members,
    extend_record,
    is_known,
    members_of,
    own_coverage,
)
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.group_relations import (
    GroupRelations,
    read_group_relations,
    relations_observation,
)
from vcenter_event_assistant.services.event_patterns.grouping import DetectionGroup, GroupScope, group_detections
from vcenter_event_assistant.services.event_patterns.query import query_event_patterns

logger = logging.getLogger(__name__)
_DEVICE_DETAILS_LIMIT = 10
_HOST_DETAILS_LIMIT = 10


def _in_cooldown(states: Sequence[AlertState], now: datetime, cooldown_minutes: int) -> bool:
    """``states`` のうち最も新しい通知から、クールダウンが過ぎていないか。通知の時刻が無ければ過ぎているとみなす。"""
    notified = [as_utc(state.last_notified_at) for state in states if state.last_notified_at is not None]
    return bool(notified) and (now - max(notified)).total_seconds() < cooldown_minutes * 60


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
class _SharedUnit:
    """共通の対象の鍵 1 つ分。同じ鍵になる複数のまとまり（時間で分かれた連鎖）は 1 つに合わせる。"""

    scope: EventPatternScope
    members: list[PatternDetection]

    def group(self) -> DetectionGroup:
        head = self.members[0]
        return DetectionGroup(
            head.pattern, head.vcenter_id, GroupScope(self.scope.kind, self.scope.value), tuple(self.members),
        )


def _resource_label(unit: _SharedUnit, relations: GroupRelations) -> str:
    head = unit.members[0]
    cluster_name = relations.cluster_name(head.vcenter_id, unit.scope.value) if unit.scope.kind == "cluster" else None
    hosts = len({m.entity_moid for m in unit.members})
    return f"{event_pattern_scope_label(unit.scope, cluster_name)}（ホスト {hosts} 台）"


def _host_names(members: Sequence[PatternDetection], entities: dict[tuple[UUID, str], ResolvedEntity]) -> str:
    hosts: dict[str, str | None] = {}
    for member in members:
        if member.entity_moid not in hosts:
            entity = entities.get((member.vcenter_id, member.entity_moid))
            hosts[member.entity_moid] = entity.name if entity else member.entity_name
    shown = [f"{name} ({moid})" if name else moid for moid, name in list(hosts.items())[:_HOST_DETAILS_LIMIT]]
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
    unit: _SharedUnit, label: str, vcenter_name: str | None,
    entities: dict[tuple[UUID, str], ResolvedEntity], relations: GroupRelations,
    stale_after: timedelta, lookback_hours: int,
) -> str:
    group = unit.group()
    pattern = group.pattern
    lines = [
        f"パターン: {pattern.title} ({alert_level_label_ja(pattern.level)})",
        f"対象: {label}",
        f"ホスト: {_host_names(group.members, entities)}",
        f"vCenter: {_vcenter_text(group.vcenter_id, vcenter_name)}",
        f"期間: {group.first_utc.isoformat()} ～ {group.last_utc.isoformat()}",
        f"件数: {group.event_count}",
    ]
    if unit.scope.kind == "cluster":
        lines.append(_relations_line(group, relations, stale_after))
    lines += [f"評価の範囲: 直近 {lookback_hours} 時間の検知", f"説明: {pattern.description}"]
    if pattern.subject == "device" and unit.scope.kind == "cluster":
        lines.append(_device_line(list(group.members)))
    return "\n".join(lines)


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
    patterns = [p for p in BUILTIN_PATTERNS if not requested or p.id in requested]
    selected = {p.id for p in patterns}
    for pattern_id in sorted(requested - selected):
        logger.warning("event_pattern rule=%s id=%s: unknown pattern %s", rule.name, rule.id, pattern_id)

    now = datetime.now(timezone.utc)
    lookback_hours = deps.settings.alert_event_eval_lookback_hours
    window_start = now - timedelta(hours=lookback_hours)
    firings = resolutions = 0
    async with session_scope(settings=deps.settings) as session:
        detections, omitted = await query_event_patterns(
            session, window_start, now, vcenter_id=None, entity_moid=None, patterns=patterns,
        )
        for pattern_id in omitted:
            logger.warning("event_pattern rule=%s id=%s: row limit exceeded for %s", rule.name, rule.id, pattern_id)
        evaluated = selected.difference(omitted)

        by_key: defaultdict[str, list[PatternDetection]] = defaultdict(list)
        shared: dict[str, _SharedUnit] = {}
        relations = GroupRelations()
        if grouping == "shared":
            relations = await read_group_relations(session, detections)
            for row in group_detections(detections, relations.clusters):
                if isinstance(row, DetectionGroup):
                    scope = EventPatternScope(row.scope.kind, row.scope.value)
                    key = event_pattern_scope_key(row.vcenter_id, scope, row.pattern.id)
                    shared.setdefault(key, _SharedUnit(scope, [])).members.extend(row.members)
                    by_key[key].extend(row.members)
                else:
                    by_key[event_pattern_context_key(row.vcenter_id, row.entity_moid, row.pattern.id)].append(row)
        else:
            for detection in detections:
                key = event_pattern_context_key(detection.vcenter_id, detection.entity_moid, detection.pattern.id)
                by_key[key].append(detection)

        states = {
            state.context_key: state
            for state in await session.scalars(select(AlertState).where(AlertState.rule_id == rule.id))
        }
        # 評価を始めた時点で「知っている」鍵（発火中の鍵と、入れ替わりで閉じた印のある鍵）の、借りる範囲
        # （vCenter とパターンごと）。規則は計画書の F2 の決定 4（R1〜R5）。
        # 本当に解消した鍵（手動・範囲外）の記録は、単位を「知っている」ことにはしないが、記録の時刻までの検知は
        # 済んだ（通知して閉じた）検知として数える（まとまりが変わって別の鍵に移っても蒸し返さない）。ホストごとの
        # 通知では、別の鍵が自分のホストの検知を済ませることは無いので使わない（shared から戻したときの残りの鍵の
        # 手動の解消は、ホストの鍵の送信を止めない）。
        known: defaultdict[tuple[UUID, str], list[tuple[str, AlertState, Coverage]]] = defaultdict(list)
        closed: defaultdict[tuple[UUID, str], list[tuple[str, Coverage]]] = defaultdict(list)
        for key, state in states.items():
            parsed = parse_event_pattern_context_key(key)
            if parsed is None:
                continue
            if is_known(state):
                known[(parsed[0], parsed[2])].append((key, state, borrowed_coverage(state)))
            elif grouping == "shared" and state.notified_members:
                closed[(parsed[0], parsed[2])].append((key, borrowed_coverage(state)))

        notifications: list[tuple[AlertState, PatternDetection]] = []
        for key, matches in by_key.items():
            detection = max(matches, key=lambda match: match.last_utc)
            members = members_of(matches)
            state = states.get(key)
            own_known = state is not None and is_known(state)
            own = own_coverage(state) if state is not None else Coverage()
            others = [
                (other, coverage) for other_key, other, coverage in known[(detection.vcenter_id, detection.pattern.id)]
                if other_key != key
            ]
            done = [c for other_key, c in closed[(detection.vcenter_id, detection.pattern.id)] if other_key != key]
            pending = [
                m for m in matches
                if not own.covers(m) and not any(c.covers(m) for _, c in others) and not any(c.covers(m) for c in done)
            ]
            if not pending:
                # R4: 検知がすべて記録の時刻までで済んでいる。発火中の鍵はそのまま（記録に今のメンバーを足す）。
                # 入れ替わりで閉じた鍵と、知っている鍵が記録している検知のある状態の無い鍵は、通知せずに発火中に
                # する（引き継ぎ）。本当に解消した鍵（手動・範囲外）は、その検知を通知した鍵の最も新しい通知が
                # 解消より前なら解消のまま（済んだ検知を蒸し返さない）。解消より後に通知された検知なら、前の出来事の
                # 解消なので、状態が無い鍵と同じく引き継ぐ。本当に解消した鍵の記録だけで済んでいる検知は、閉じた
                # 検知なので発火させない。
                sources = [other for other, c in others if any(c.knows(m) for m in matches)]
                if state is not None and state.state == "firing":
                    extend_record(state, members)
                elif own_known:
                    states[key] = _take_over(session, rule, key, state, members, [state, *sources])
                elif sources and (state is None or _notified_after_resolve(state, sources)):
                    states[key] = _take_over(session, rule, key, state, members, sources)
                continue
            # 本当に解消した鍵（手動・範囲外）の新しい検知は、ホストごとの通知と同じく通知する。
            truly_resolved = state is not None and not own_known
            if not truly_resolved:
                # R2: 知らない単位（R1。ホストの鍵・@cluster はホスト、@device は〔ホスト, デバイス〕）が 1 つでも
                # あれば、クールダウンに関係なく通知する。R3: すべて知っている単位の延長なら、それらを記録している
                # 鍵（自分を含む）の最も新しい通知でクールダウンを判定し、クールダウン中は吸収する。
                unknown = [
                    m for m in pending if not (own_known and own.knows(m)) and not any(c.knows(m) for _, c in others)
                ]
                if not unknown:
                    sources = [other for other, c in others if any(c.knows(m) for m in pending)]
                    clock = [state, *sources] if state is not None else sources
                    if _in_cooldown(clock, now, cooldown):
                        if state is not None and state.state == "firing":
                            state.fired_at = max(as_utc(state.fired_at), detection.last_utc)
                            extend_record(state, members)
                        else:
                            states[key] = _take_over(session, rule, key, state, members, clock)
                        continue
            if state is None:
                state = AlertState(rule_id=rule.id, context_key=key)
                session.add(state)
            state.state = "firing"
            state.fired_at = detection.last_utc
            state.last_notified_at = now
            state.resolved_at = None
            state.handed_over_at = None
            state.notified_members = encode_members(members)
            notifications.append((state, detection))
            firings += 1

        # 範囲の検知（vCenter とパターンごと）。鍵が閉じるとき、記録の単位の検知がほかの鍵に移っていれば、
        # 入れ替わりで閉じた印を付ける（R5）。印のある鍵は、単位の検知が範囲から無くなったら印を消す。
        present: defaultdict[tuple[UUID, str], list[PatternDetection]] = defaultdict(list)
        for found in detections:
            present[(found.vcenter_id, found.pattern.id)].append(found)
        for key, state in states.items():
            if key in by_key or (state.state != "firing" and state.handed_over_at is None):
                continue
            parsed = parse_event_pattern_context_key(key)
            if parsed is None:
                continue
            pattern_id = parsed[2]
            if not (pattern_id in evaluated or (requested and pattern_id not in requested)):
                continue
            coverage = borrowed_coverage(state)
            moved = any(coverage.knows(found) for found in present[(parsed[0], pattern_id)])
            if state.state == "firing":
                state.state = "resolved"
                state.resolved_at = now
                state.handed_over_at = now if moved else None
                resolutions += 1
            elif not moved:
                state.handed_over_at = None

        if notifications:
            vcenter_ids = {detection.vcenter_id for _, detection in notifications}
            rows = await session.execute(select(VCenter.id, VCenter.name).where(VCenter.id.in_(vcenter_ids)))
            names = {row.id: row.name for row in rows}
            keys = [state.context_key for state, _ in notifications]
            keys += [
                event_pattern_context_key(m.vcenter_id, m.entity_moid, m.pattern.id)
                for state, _ in notifications if state.context_key in shared
                for m in shared[state.context_key].members
            ]
            entities = await resolve_event_pattern_entities(session, keys)
            stale_after = timedelta(seconds=2 * deps.settings.inventory_sync_interval_seconds)
            for state, detection in notifications:
                unit = shared.get(state.context_key)
                if unit is not None:
                    label = _resource_label(unit, relations)
                    state.resource_label = label
                    details = _shared_details(
                        unit, label, names.get(detection.vcenter_id), entities, relations, stale_after, lookback_hours,
                    )
                    deps.queue_notify(rule, state, {"details": details, "resource_label": label})
                    continue
                state.resource_label = None
                entity = entities.get((detection.vcenter_id, detection.entity_moid))
                entity_name = entity.name if entity else detection.entity_name
                details = _details(
                    detection, names.get(detection.vcenter_id), entity_name, by_key[state.context_key],
                )
                deps.queue_notify(rule, state, {"details": details})
        await deps.persist_pending(session)

    return firings, resolutions


def _notified_after_resolve(state: AlertState, sources: Sequence[AlertState]) -> bool:
    """本当に解消した鍵の検知を記録している鍵が、その解消より後に通知したか（R4）。

    手動の解消は、それまでに通知した検知を閉じる。解消より後の通知は別の出来事なので、解消のまま閉じ込めない
    （範囲外で解消した古い鍵に、まとまりが割れて新しい検知が戻ってくる場合）。
    """
    notified = [as_utc(other.last_notified_at) for other in sources if other.last_notified_at is not None]
    return bool(notified) and state.resolved_at is not None and max(notified) > as_utc(state.resolved_at)


def _take_over(
    session: AsyncSession, rule: AlertRule, key: str, state: AlertState | None, members: dict[str, datetime],
    sources: Sequence[AlertState],
) -> AlertState:
    """通知せずに発火中にする（引き継ぎ。R3 のクールダウン中の延長と、R4 の済んでいる検知だけの鍵）。

    クールダウンを引き継ぐため、``sources``（検知の単位を記録している知っている鍵。自分を含むことがある）のうち
    最も新しい通知の時刻を写す。記録には今のメンバーを書く（次の評価で、同じ検知を新しい出来事と数えないため）。
    自分の通知が無いので、概要の表記（``resource_label``）は空にする。
    """
    if state is None:
        state = AlertState(rule_id=rule.id, context_key=key)
        session.add(state)
    notified = [as_utc(other.last_notified_at) for other in sources if other.last_notified_at is not None]
    state.state = "firing"
    state.fired_at = max(members.values())
    state.resolved_at = None
    state.handed_over_at = None
    state.resource_label = None
    state.last_notified_at = max(notified) if notified else None
    state.notified_members = encode_members(members)
    return state
