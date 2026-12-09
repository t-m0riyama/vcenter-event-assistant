"""
Playwright ドキュメント用スクリーンショット向けの最小 DB シード。

環境変数 ``SCREENSHOT_E2E_SEED=1`` のときのみ実行する。本番では無効のままとする。

投入内容: vCenter・イベント種別ガイド・イベントに加え、グラフタブ既定キー向けの
``MetricSample``（``datastore.space.used_bytes`` の時系列）、日次ダイジェスト 1 件、
イベントスコア型アラートルール 1 件と通知履歴 1 行を含む。

タイムライン（既定は直近 1 時間）が 4 種類の出来事と件数の推移グラフを示すよう、対象名つきのイベント、
デモ用ホストの CPU・メモリのサンプル（期間内で始まって終わる超過区間を 1 つずつ）、重大度 error 以上のログも入れる。
インシデントには、未解決と解決済みの記録、経過、イベントと通知の写し、保存したタイムラインを入れる。
モックモードで診断が有効で、暗号化の鍵がある場合は、診断の手順と結果の例も入れる。
平常との比較が出るよう、過去の週の集計行を入れ、今の時間帯は集計のジョブを 1 回流して作る。
名前はすべてデモと分かるもの（実在のホスト・アカウントに見えるものは使わない）。
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.chat import IncidentTimelineBuildRequest
from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewRequest
from vcenter_event_assistant.api.schemas.incidents import TimedSource
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.config_values import value_hash
from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertRule,
    DigestRecord,
    EventEntity,
    EventRecord,
    EventTypeGuide,
    Incident,
    IncidentAlert,
    IncidentEntry,
    IncidentEvent,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
    InventorySyncState,
    LogPatternBackfillState,
    LogRecord,
    MetricSample,
    VCenter,
    VCenterAlarmInterval,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.dev.baseline_seed import DemoMetric, seed_baseline_history
from vcenter_event_assistant.dev.diagnostics_seed import seed_screenshot_diagnostics
from vcenter_event_assistant.dev.inventory_seed import seed_inventory
from vcenter_event_assistant.dev.pattern_seed import add_pdl_demo_events
from vcenter_event_assistant.mocks.mock_inventory import (
    SCREENSHOT_DATASTORE,
    MOCK_FAN_SENSOR,
    SCREENSHOT_HOSTS,
    SCREENSHOT_VCENTER_NAME,
    SCREENSHOT_VMS,
    mock_entity_states,
    mock_inventory,
    mock_inventory_config,
)
from vcenter_event_assistant.plugins.builtin import EventsCollector, TasksCollector
from vcenter_event_assistant.rules.notable import final_notable_score
from vcenter_event_assistant.services.incident_timeline_view import build_incident_timeline_view
from vcenter_event_assistant.services.baseline.rollup import run_rollup
from vcenter_event_assistant.services.incidents import (
    add_alert_links,
    add_links,
    copy_event,
    record_link_additions,
    reference_snapshot,
)
from vcenter_event_assistant.services.entity_state import persist_entity_states
from vcenter_event_assistant.services.inventory_config import persist_inventory_config
from vcenter_event_assistant.services.log_patterns.ledger import update_ledger
from vcenter_event_assistant.services.log_patterns.masking import MASK_VERSION, mask_message, pattern_key
from vcenter_event_assistant.settings_binding import require_settings

_EVENT_TYPES = (
    "vim.event.ScreenshotDemoEvent",
    "vim.event.ScreenshotDemoEventB",
    "vim.event.ScreenshotDemoEventC",
)


async def run_screenshot_e2e_seed_if_enabled() -> None:
    """``SCREENSHOT_E2E_SEED=1`` のとき、未シードならドキュメント用の最小行を挿入する。"""
    if os.environ.get("SCREENSHOT_E2E_SEED") != "1":
        return

    async with session_scope() as session:
        res = await session.execute(
            select(VCenter).where(VCenter.name == SCREENSHOT_VCENTER_NAME)
        )
        if existing := res.scalar_one_or_none():
            now = datetime.now(timezone.utc)
            await seed_inventory(session, existing, now)
            # 既存のデモでは、同じ再構成イベントの時刻を基準にして構成だけを補う。
            reconfigured_at = await session.scalar(
                select(EventRecord.occurred_at).where(
                    EventRecord.vcenter_id == existing.id,
                    EventRecord.chain_id == 9_003_001,
                    EventRecord.event_type == "vim.event.VmReconfiguredEvent",
                ).order_by(EventRecord.id).limit(1)
            )
            if reconfigured_at is not None:
                await _seed_inventory_config(session, existing, as_utc(reconfigured_at) + timedelta(minutes=45))
            await _seed_entity_states(session, existing, now)
            await seed_screenshot_diagnostics(session, existing, now)
            await _seed_alarm_intervals(session, existing, now)
            return

        vc = VCenter(
            name=SCREENSHOT_VCENTER_NAME,
            host="127.0.0.1",
            port=443,
            username="u",
            password="p",
            is_enabled=True,
        )
        session.add(vc)
        await session.flush()

        guides = (
            EventTypeGuide(
                event_type=_EVENT_TYPES[0],
                general_meaning="（デモ）代表的な意味の説明です。",
                typical_causes="（デモ）想定される原因です。",
                remediation="（デモ）対処の例です。",
                action_required=False,
            ),
            EventTypeGuide(
                event_type=_EVENT_TYPES[1],
                general_meaning="（デモ）別種別の意味。",
                typical_causes="（デモ）原因。",
                remediation="（デモ）対処。",
                action_required=False,
            ),
            EventTypeGuide(
                event_type=_EVENT_TYPES[2],
                general_meaning="（デモ）三番目の種別。",
                typical_causes="（デモ）原因。",
                remediation="（デモ）対処。",
                action_required=False,
            ),
        )
        for g in guides:
            session.add(g)

        now = datetime.now(timezone.utc)
        await seed_inventory(session, vc, now)
        await _seed_inventory_config(session, vc, now)
        await _seed_entity_states(session, vc, now)
        vm_moid, vm_name = SCREENSHOT_VMS[2]
        session.add(
            EventRecord(
                vcenter_id=vc.id,
                occurred_at=now,
                event_type=_EVENT_TYPES[0],
                message="（デモ）スクリーンショット用イベント",
                severity="info",
                entity_name=vm_name,
                entity_type="VirtualMachine",
                entity_moid=vm_moid,
                entities=[
                    EventEntity(
                        vcenter_id=vc.id,
                        role="vm",
                        position=0,
                        is_primary=True,
                        entity_name=vm_name,
                        entity_type="VirtualMachine",
                        entity_moid=vm_moid,
                    )
                ],
                vmware_key=9_001_001,
                notable_score=10,
            ),
        )

        await _seed_timeline_demo(session, vc.id, now)
        _seed_top_vms(session, vc.id, now)

        # グラフタブはキー一覧の先頭（`datastore.space.used_bytes`）が既定選択になるため、その系列を投入する。
        _doc_metric_key = "datastore.space.used_bytes"
        ds_moid, ds_name = SCREENSHOT_DATASTORE
        for i in range(32):
            sampled = now - timedelta(minutes=2 * (31 - i))
            session.add(
                MetricSample(
                    vcenter_id=vc.id,
                    sampled_at=sampled,
                    entity_type="Datastore",
                    entity_moid=ds_moid,
                    entity_name=ds_name,
                    metric_key=_doc_metric_key,
                    value=float(1_000_000_000 + i * 12_500_000),
                ),
            )

        period_end = now.replace(minute=0, second=0, microsecond=0)
        period_start = period_end - timedelta(days=1)
        session.add(
            DigestRecord(
                period_start=period_start,
                period_end=period_end,
                kind="daily",
                body_markdown=(
                    "# 日次ダイジェスト（デモ）\n\n"
                    "## 概要\n\nスクリーンショット用の最小サンプルです。\n"
                ),
                status="ok",
                llm_model=None,
                created_at=now,
            ),
        )

        rule = AlertRule(
            name="デモ: イベントスコア",
            rule_type="event_score",
            is_enabled=True,
            alert_level="warning",
            config={"threshold": 50, "cooldown_minutes": 60},
        )
        session.add(rule)
        await session.flush()
        alert = AlertHistory(
            rule_id=rule.id,
            alert_level="warning",
            state="firing",
            context_key=_EVENT_TYPES[0],
            occurred_at=now,
            notified_at=now,
            channel="email",
            success=True,
            delivery_status="succeeded",
            attempt_count=1,
            last_attempt_at=now,
        )
        session.add(alert)
        await session.flush()
        await _seed_incidents(session, vc, now, alert)
        await seed_screenshot_diagnostics(session, vc, now)
        await _seed_alarm_intervals(session, vc, now)
        await _seed_baseline_history(session, vc.id, now)
    # スケジューラを止めて撮るので、今の時間帯の集計はここで作る。
    await run_rollup(require_settings(), now=now)


def _seed_top_vms(session: AsyncSession, vcenter_id: uuid.UUID, now: datetime) -> None:
    """demo-esxi-02 のメモリ逼迫と、そのホストに所属する上位 VM の観測点を入れる。"""
    host = SCREENSHOT_HOSTS[1]
    # demo-vm-01 は 40 分前に demo-esxi-02 へ移動済み。demo-vm-04 は同ホストに常駐。
    vm_01, vm_04 = SCREENSHOT_VMS[0], SCREENSHOT_VMS[3]
    host_values = (
        ("host.cpu.ready_pct", 6.25),
        ("host.mem.state", 2),
        ("host.disk.max_latency_ms", 32.5),
    )
    vm_values = (
        ("vm.cpu.ready_pct", 8.75),
        ("vm.cpu.costop_pct", 3.5),
        ("vm.mem.balloon_bytes", 512 * 1024**2),
        ("vm.mem.swapped_bytes", 128 * 1024**2),
        ("vm.disk.latency_ms", 28.5),
    )
    # VM によって上位から外れる回があり、グラフに欠けが出る。
    for (moid, name), entity_type, values, samples in (
        (host, "HostSystem", host_values, ((36, 0.75), (31, 1), (26, 0.75))),
        (vm_01, "VirtualMachine", vm_values, ((36, 0.75), (31, 1), (21, 0.75), (16, 0.5))),
        (vm_04, "VirtualMachine", vm_values, ((31, 0.5), (26, 0.75), (21, 0.75))),
    ):
        session.add_all(
            MetricSample(
                vcenter_id=vcenter_id,
                sampled_at=now - timedelta(minutes=minutes),
                entity_type=entity_type,
                entity_moid=moid,
                entity_name=name,
                metric_key=key,
                value=int(peak * scale) if key == "host.mem.state" else peak * scale,
            )
            for minutes, scale in samples
            for key, peak in values
        )


async def _seed_baseline_history(session: AsyncSession, vcenter_id: uuid.UUID, now: datetime) -> None:
    """平常との比較のデモ。demo-esxi-01 の CPU と demo-esxi-02 のメモリは、いつもの週より高い。"""
    (moid1, name1), (moid2, name2), *_ = SCREENSHOT_HOSTS

    def wobble(base: float) -> Callable[[int, int], float]:
        return lambda k, hour: base + 2.0 * (k % 3) + (hour % 4)

    await seed_baseline_history(
        session, require_settings(), vcenter_id, now,
        metrics=(
            DemoMetric(moid1, name1, "host.cpu.usage_pct", wobble(18.0)),
            DemoMetric(moid2, name2, "host.cpu.usage_pct", wobble(34.0)),
            DemoMetric(moid1, name1, "host.mem.usage_pct", wobble(52.0)),
            DemoMetric(moid2, name2, "host.mem.usage_pct", wobble(40.0)),
        ),
        event_counts={_EVENT_TYPES[0]: 1, "vim.event.HostConnectionLostEvent": 0},
        log_errors={"demo-esxi-01": 1, "demo-esxi-02": 0},
    )


_DEMO_INSTANCE = "demo-instance"


async def _seed_alarm_intervals(session: AsyncSession, vcenter: VCenter, now: datetime) -> None:
    """「選択期間のアラーム」用の区間を入れる。既定の表示期間（直近 1 時間）に重なるよう、時刻は now からの相対にする。

    e2e は ``SCHEDULER_ENABLED=false`` で起動し、現在値の取得は動かない。そのため、開いている区間は
    画面では「状態不明（最終確認 …）」と出る（最終確認は 12 分前で、収集が止まっていると読める）。
    種データの区間（``_DEMO_INSTANCE`` の ``9001.1``）が無いときだけ補う。
    """
    if await session.scalar(
        select(VCenterAlarmInterval.id).where(
            VCenterAlarmInterval.vcenter_id == vcenter.id,
            VCenterAlarmInterval.instance_uuid == _DEMO_INSTANCE,
            VCenterAlarmInterval.alarm_key == "9001.1",
        ).limit(1)
    ) is not None:
        return

    def ago(minutes: float) -> datetime:
        return now - timedelta(minutes=minutes)

    host_01, host_02 = SCREENSHOT_HOSTS
    vm_01, vm_02 = SCREENSHOT_VMS[:2]
    # (alarm_key, alarm_moid, アラーム名, 対象, 種別, 発生, 最後に見た, 解消, 理由, 途切れ, 最大, 最後, 確認)
    rows = (
        # 開いている重大。CPU の超過（31〜21 分前）と重なる。
        ("9001.1", "alarm-9001", "（デモ）ホストの CPU 使用率", host_01, "HostSystem", 31, 12, None, None, 0, "red", "red", False),
        # 期間の途中で解消した警告。
        ("9002.1", "alarm-9002", "（デモ）仮想マシンのメモリ使用率", vm_01, "VirtualMachine", 48, 40, 38, "cleared", 0, "yellow", "yellow", True),
        # 接続先の変更などで閉じた区間。
        ("9003.1", "alarm-9003", "（デモ）ホストの接続状態", host_02, "HostSystem", 20, 14, 14, "unknown", 0, "red", "yellow", None),
        # 期間より前に発生し、途中で取得が途切れた重大。重大から警告に下がって解消した。
        ("9004.1", "alarm-9004", "（デモ）仮想マシンのディスク遅延", vm_02, "VirtualMachine", 75, 18, 16, "cleared", 1, "red", "yellow", False),
    )
    for key, alarm_moid, name, (moid, entity), entity_type, start, seen, ended, reason, gaps, high, last, ack in rows:
        session.add(VCenterAlarmInterval(
            vcenter_id=vcenter.id,
            instance_uuid=_DEMO_INSTANCE,
            alarm_key=key,
            alarm_moid=alarm_moid,
            alarm_name=name,
            entity_moid=moid,
            entity_type=entity_type,
            entity_name=entity,
            triggered_at=ago(start),
            last_triggered_at=ago(start),
            first_seen_at=ago(start),
            last_seen_at=ago(seen),
            ended_at=ago(ended) if ended is not None else None,
            end_reason=reason,
            gap_count=gaps,
            max_severity=high,
            last_severity=last,
            acknowledged=ack,
        ))


async def _seed_inventory_config(session: AsyncSession, vcenter: VCenter, now: datetime) -> None:
    state = await session.get(InventorySyncState, vcenter.id)
    if state is not None and state.config_first_success_at is not None:
        return

    inventory = mock_inventory(now, vcenter_name=vcenter.name)
    vm = SCREENSHOT_VMS[0][0]
    host = SCREENSHOT_HOSTS[0][0]
    # 最初の観測は、53 分前に始まるホストのメンテナンスより前に置く。
    for minutes in (55, 40, 25):
        at = now - timedelta(minutes=minutes)
        config = mock_inventory_config(at, observation=inventory, vcenter_name=vcenter.name)
        config.started_at = config.observed_at = at
        if minutes == 55:
            value = config.values[vm, "vm_config"]
            value.update(num_cpu=2, memory_mb=4096)
            # 保存する構成と同じ値から版を作る。
            config.change_versions[vm] = value_hash(value)
        if minutes > 25:
            # ホストのメンテナンスのカードと重ならない観測で VLAN が変わる。
            portgroup = config.values[host, "host_portgroup"]["VM Network"]
            assert isinstance(portgroup, dict)
            portgroup["vlan_id"] = 10
        await persist_inventory_config(session, vcenter.id, config)
        await session.flush()


async def _seed_entity_states(session: AsyncSession, vcenter: VCenter, now: datetime) -> None:
    """VM とホストの今の状態と、スナップショットの数とファンの状態の変化を 1 つずつ入れる（Issue #564・#561）。

    最後の観測はモック（``mock_entity_states``）と同じ値にし、後のモックの収集で変化を作らない。
    """
    state = await session.get(InventorySyncState, vcenter.id)
    if state is not None and state.state_first_success_at is not None:
        return

    inventory = mock_inventory(now, vcenter_name=vcenter.name)
    vm = SCREENSHOT_VMS[1][0]
    for minutes in (55, 25):
        at = now - timedelta(minutes=minutes)
        observation = mock_entity_states(at, observation=inventory, vcenter_name=vcenter.name)
        observation.started_at = observation.observed_at = at
        if minutes == 55:
            observation.entities[vm].values["vm.snapshots", ""] = {
                "count": 0,
                "oldest_created_at": None,
            }
            # 1 台目のホストのファンが黄から緑に戻った変化（Issue #561）。
            fan = observation.entities[SCREENSHOT_HOSTS[0][0]].values["host.sensor", MOCK_FAN_SENSOR]
            fan["health"] = "yellow"
        await persist_entity_states(session, vcenter.id, observation)
        await session.flush()


async def _seed_incidents(session: AsyncSession, vcenter: VCenter, now: datetime, alert: AlertHistory) -> None:
    actor = "demo-operator"
    start = now - timedelta(hours=1)
    request = IncidentTimelineViewRequest(from_time=start, to_time=now, vcenter_id=vcenter.id)
    build_request = IncidentTimelineBuildRequest(from_time=start, to_time=now, vcenter_id=vcenter.id)
    result = await build_incident_timeline_view(session, request, owner_key="screenshot-seed")
    snapshot = IncidentTimelineManualSnapshot(
        from_time=start,
        to_time=now,
        timestamp_utc=now,
        operator_note="デモ: ホスト切断を調べたときのタイムライン",
        build_request_payload=build_request.model_dump(mode="json", by_alias=True, exclude_none=True),
        view_request_payload=request.model_dump(mode="json", by_alias=True),
        result_payload=result.model_dump(mode="json"),
        created_at=now,
    )
    unresolved = Incident(
        title="デモ: ホスト接続が断続的に切断",
        status="monitoring",
        level="error",
        assignee=actor,
        summary="ホストの切断が繰り返されたため、管理ネットワークを確認しました。再発がないか監視しています。",
        started_at=now - timedelta(minutes=54),
        created_at=now - timedelta(minutes=32),
        updated_at=now,
        created_by=actor,
        updated_by=actor,
    )
    resolved = Incident(
        title="デモ: 仮想マシンの構成変更を確認",
        status="resolved",
        level="warning",
        assignee=actor,
        summary="予定していた仮想マシンの再構成であることを確認し、対応を完了しました。",
        started_at=now - timedelta(minutes=45),
        resolved_at=now - timedelta(minutes=5),
        created_at=now - timedelta(minutes=40),
        updated_at=now - timedelta(minutes=5),
        created_by=actor,
        updated_by=actor,
    )
    session.add_all([snapshot, unresolved, resolved])
    await session.flush()
    events = list(await session.scalars(select(EventRecord).where(
        EventRecord.vcenter_id == vcenter.id,
        EventRecord.event_type.in_(("vim.event.HostConnectionLostEvent", "vim.event.VmReconfiguredEvent")),
    ).order_by(EventRecord.occurred_at)))
    for incident, sources in (
        (unresolved, [event for event in events if event.event_type == "vim.event.HostConnectionLostEvent"]),
        (resolved, [event for event in events if event.event_type == "vim.event.VmReconfiguredEvent"]),
    ):
        event_batch = await add_links(session, incident.id, IncidentEvent, [
            TimedSource(id=event.id, occurred_at=event.occurred_at) for event in sources
        ], copy_event, actor, incident.updated_at)
        if incident is resolved:
            record_link_additions(session, incident.id, actor, incident.updated_at, (IncidentEvent, event_batch))
            continue
        alert_batch = await add_alert_links(
            session, incident.id, [TimedSource(id=alert.id, occurred_at=alert.occurred_at)],
            require_settings().perf_sample_interval_seconds, actor, now,
        )
        snapshot_batch = await add_links(
            session, incident.id, IncidentSnapshot, [snapshot.id], reference_snapshot, actor, now,
        )
        record_link_additions(
            session, incident.id, actor, now,
            (IncidentEvent, event_batch), (IncidentAlert, alert_batch), (IncidentSnapshot, snapshot_batch),
        )
    session.add_all([
        IncidentEntry(
            incident_id=unresolved.id, kind="note", body="切断が発生した時刻と対象ホストを確認しました。",
            author=actor, created_at=now - timedelta(minutes=25),
        ),
        IncidentEntry(
            incident_id=unresolved.id, kind="change", body="状態を「対応中」から「様子見」に変えました。",
            author=actor, created_at=now - timedelta(minutes=8),
        ),
        IncidentEntry(
            incident_id=resolved.id, kind="note", body="変更の予定とイベントの時刻が一致しました。",
            author=actor, created_at=now - timedelta(minutes=6),
        ),
    ])


async def _seed_timeline_demo(session: AsyncSession, vcenter_id: uuid.UUID, now: datetime) -> None:
    """タイムライン用のデモ行（イベント・メトリクス・ログ）を足す。"""

    def ago(minutes: float) -> datetime:
        return now - timedelta(minutes=minutes)

    # 既定の期間（直近 1 時間）に収まるよう、タイムライン用の行を 6〜54 分前に置く。
    # (何分前, 種別, 対象, スコア, 重大度, メッセージ)。同じ種別・同じ対象の連続（2 件）を 1 組含む。
    events = (
        (46, _EVENT_TYPES[1], "demo-vm-01", 60, "warning", "（デモ）仮想マシンの状態が変わりました"),
        (42, _EVENT_TYPES[0], "demo-vm-02", 5, "info", "（デモ）通常の操作です"),
        (41, _EVENT_TYPES[0], "demo-vm-02", 5, "info", "（デモ）通常の操作です"),
        (33, _EVENT_TYPES[2], "demo-esxi-01", 85, "error", "（デモ）ホストで要確認の事象が起きました"),
        (15, _EVENT_TYPES[1], "demo-vm-01", 30, "warning", "（デモ）仮想マシンの状態が再び変わりました"),
        # 切断の行は既存のイベントより前に置き、通常の採点を使う。
        *((minutes, "vim.event.HostConnectionLostEvent", "demo-esxi-01", None, "info",
           "（デモ）ホストと vCenter の接続が切れました") for minutes in (54, 51, 48)),
    )
    # ホストのエラー（33 分前）より前に構成変更を入れる。
    config_changes = (
        (53, "vim.event.EnteredMaintenanceModeEvent", "demo-esxi-01", "メンテナンスモードに入りました", None),
        (50, "vim.event.ExitMaintenanceModeEvent", "demo-esxi-01", "メンテナンスモードを出ました", None),
        (45, "vim.event.VmReconfiguredEvent", "demo-vm-01", "仮想マシンを再構成しました", 9_003_001),
        (44, "task.success.VirtualMachine.reconfigure", "demo-vm-01", "再構成のタスクが完了しました", 9_003_001),
    )
    config_metadata = {event_type: chain_id for _, event_type, _, _, chain_id in config_changes}
    events += tuple(
        (minutes, event_type, entity, 0, "info", f"（デモ）{message}")
        for minutes, event_type, entity, message, _ in config_changes
    )
    host_moids = {name: moid for moid, name in SCREENSHOT_HOSTS}
    vm_moids = {name: moid for moid, name in SCREENSHOT_VMS}
    for i, (minutes, event_type, entity, score, severity, message) in enumerate(events):
        if score is None:
            score = final_notable_score(event_type=event_type, severity=severity, message=message)
        is_host = entity in host_moids
        entity_type = "HostSystem" if is_host else "VirtualMachine"
        entity_moid = host_moids[entity] if is_host else vm_moids[entity]
        session.add(
            EventRecord(
                vcenter_id=vcenter_id,
                collector_id=(
                    TasksCollector.manifest.id if event_type.startswith("task.") else EventsCollector.manifest.id
                ),
                occurred_at=ago(minutes),
                event_type=event_type,
                message=message,
                severity=severity,
                user_name="demo-operator" if event_type in config_metadata else None,
                chain_id=config_metadata.get(event_type),
                entity_name=entity,
                entity_type=entity_type,
                entity_moid=entity_moid,
                entities=[EventEntity(
                    vcenter_id=vcenter_id, role="host" if is_host else "vm", position=0,
                    is_primary=True, entity_name=entity, entity_type=entity_type, entity_moid=entity_moid,
                )],
                vmware_key=9_002_001 + i,
                notable_score=score,
            ),
        )
    # 障害パターンのまとまり（Issue #573）: 同じ naa のデバイスの PDL がインベントリのホスト 2 台、
    # mpx. のデバイスの PDL が 1 台（イベントの対象はインベントリにあるものだけにする）。
    add_pdl_demo_events(
        session, vcenter_id, at=ago(25),
        shared_hosts=SCREENSHOT_HOSTS, local_hosts=SCREENSHOT_HOSTS[:1], first_key=9_005_001,
    )

    # 3 分間隔の CPU・メモリ。CPU は demo-esxi-01 が 30〜21 分前に 80% 以上、
    # メモリは demo-esxi-02 が 36〜27 分前に 85% 以上（どちらも期間内で始まって終わる）。
    cpu_breach = {30, 27, 24, 21}
    mem_breach = {36, 33, 30, 27}
    for step, minutes in enumerate(range(51, 5, -3)):
        for host_index, (moid, name) in enumerate(SCREENSHOT_HOSTS):
            cpu = 35.0 + 3 * ((step + host_index) % 4)
            mem = 55.0 + 2 * ((step + host_index) % 3)
            if host_index == 0 and minutes in cpu_breach:
                cpu = 88.0 + (minutes % 5)
            if host_index == 1 and minutes in mem_breach:
                mem = 91.0 + (minutes % 4)
            for metric_key, value in (("host.cpu.usage_pct", cpu), ("host.mem.usage_pct", mem)):
                session.add(
                    MetricSample(
                        vcenter_id=vcenter_id,
                        sampled_at=ago(minutes),
                        entity_type="HostSystem",
                        entity_moid=moid,
                        entity_name=name,
                        metric_key=metric_key,
                        value=value,
                    ),
                )

    # 重大度 error 以上のログ。同じホスト・同じ種類の連続（3 件。間に別の出来事を挟まない）を 1 組と、別のホストの critical を 1 件。
    logs = (
        (40, "demo-esxi-01", "vmkernel", "error", "（デモ）ストレージへの応答が遅れています"),
        (39, "demo-esxi-01", "vmkernel", "error", "（デモ）ストレージへの応答が遅れています"),
        (38, "demo-esxi-01", "vmkernel", "error", "（デモ）ストレージへの応答が遅れています"),
        (28, "demo-esxi-02", "hostd", "critical", "（デモ）管理サービスが応答しません"),
        # ホストのエラー（33 分前）に先立ち、同じ型が info から初めて warning になる。
        (49, "demo-esxi-01", "vmkernel", "info", "（デモ）ストレージの再試行に 110ms かかりました"),
        (47, "demo-esxi-01", "vmkernel", "warning", "（デモ）ストレージの再試行に 523ms かかりました"),
        (44, "demo-esxi-01", "vmkernel", "warning", "（デモ）ストレージの再試行に 785ms かかりました"),
    )
    # デモだけの DB では埋め戻し済みとして始める。
    has_existing_logs = await session.scalar(select(LogRecord.id).limit(1)) is not None
    templates = {}
    records = []
    for i, (minutes, host, kind, severity, message) in enumerate(logs):
        at = ago(minutes)
        template = mask_message(message)
        key = pattern_key(kind, template)
        templates[key] = template
        records.append(LogRecord(
            vcenter_id=vcenter_id,
            collector_id="demo.logs",
            source_id=f"demo-source-{host}",
            host=host,
            log_kind=kind,
            file_generation="demo",
            byte_offset=i * 200,
            occurred_at=at,
            collected_at=at,
            effective_at=at,
            severity=severity,
            message=message,
            pattern_key=key,
            pattern_version=MASK_VERSION,
        ))
    session.add_all(records)
    await session.flush()
    started_at = now - timedelta(days=require_settings().log_pattern_warmup_days + 1)
    await update_ledger(session, records, templates, started_at=started_at)

    if not has_existing_logs:
        state = await session.get(LogPatternBackfillState, MASK_VERSION)
        if state is not None and state.pending_upper_id is None:
            max_id = max(record.id for record in records)
            state.upper_id = state.last_id = state.pending_upper_id = max_id
            state.pending_recorded_at = now
            state.completed_at = now
