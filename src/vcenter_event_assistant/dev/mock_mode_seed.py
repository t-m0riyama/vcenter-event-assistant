"""
``MOCK_MODE=1`` 時のデモ用 DB シード。

投入内容: デモ vCenter・イベント種別ガイド・イベント・ホスト／Datastore メトリクス・
簡易アラートルール・平常との比較用の過去の週の集計。同一 vCenter 名が既にあれば何もしない（冪等）。
ガイドの ``event_type`` は本番データと衝突しない ``MockDemo*`` 名を使う。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from vcenter_event_assistant.db.models import (
    AlertRule,
    EventEntity,
    EventRecord,
    EventTypeGuide,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.dev.baseline_seed import DemoMetric, seed_baseline_history
from vcenter_event_assistant.dev.inventory_seed import seed_inventory
from vcenter_event_assistant.dev.pattern_seed import add_pdl_demo_events
from vcenter_event_assistant.mocks.mock_collectors import MOCK_HOST_MOID, MOCK_VM_MOID
from vcenter_event_assistant.mocks.mock_inventory import MOCK_HOSTS
from vcenter_event_assistant.rules.notable import final_notable_score
from vcenter_event_assistant.services.entity_state_judgement import (
    EXPIRY_CONDITIONS,
    MOUNT_CONDITION,
    SENSOR_CONDITION,
    TIME_CONDITIONS,
)
from vcenter_event_assistant.settings_binding import require_settings

logger = logging.getLogger(__name__)

_MOCK_VC_NAME = "mock-demo-vc"
# 実環境の event_type_guides と衝突しないデモ専用名
_EVENT_TYPES = (
    "vim.event.MockDemoVmPoweredOnEvent",
    "vim.event.MockDemoAlarmStatusChangedEvent",
    "vim.event.MockDemoHostConnectionLostEvent",
)


async def run_mock_mode_seed_if_enabled() -> None:
    """``settings.mock_mode`` のとき、未シードならデモデータを挿入する。"""
    settings = require_settings()
    if not settings.mock_mode:
        return

    async with session_scope(settings=settings) as session:
        res = await session.execute(select(VCenter).where(VCenter.name == _MOCK_VC_NAME))
        if existing := res.scalar_one_or_none():
            await seed_inventory(session, existing, datetime.now(timezone.utc))
            logger.info("MOCK_MODE seed skipped (already present): %s", _MOCK_VC_NAME)
            return

        vc = VCenter(
            name=_MOCK_VC_NAME,
            host="mock.vcenter.local",
            port=443,
            username="mock-user",
            password="mock-password",
            is_enabled=True,
        )
        session.add(vc)
        await session.flush()

        meanings = (
            "（モック）仮想マシンの電源投入イベントです。",
            "（モック）アラーム状態の変化です。",
            "（モック）ホストとの接続が失われたことを示します。",
        )
        causes = (
            "（モック）管理者操作または自動化による起動。",
            "（モック）しきい値超過や状態遷移。",
            "（モック）ネットワーク障害・ホスト停止・管理エージェント異常。",
        )
        remediations = (
            "（モック）意図した起動か確認する。",
            "（モック）アラーム定義と対象オブジェクトを確認する。",
            "（モック）ホストの電源・ネットワーク・vpxa/hostd を確認する。",
        )
        for i, et in enumerate(_EVENT_TYPES):
            existing_guide = await session.execute(
                select(EventTypeGuide).where(EventTypeGuide.event_type == et)
            )
            if existing_guide.scalar_one_or_none() is not None:
                continue
            session.add(
                EventTypeGuide(
                    event_type=et,
                    general_meaning=meanings[i],
                    typical_causes=causes[i],
                    remediation=remediations[i],
                    action_required=(i > 0),
                ),
            )

        now = datetime.now(timezone.utc)
        await seed_inventory(session, vc, now)
        events = (
            (45, _EVENT_TYPES[0], False, "info", 10),
            (30, _EVENT_TYPES[1], False, "warning", 30),
            (15, _EVENT_TYPES[2], True, "error", 50),
            *((minutes, "vim.event.HostConnectionLostEvent", True, "info", None) for minutes in (12, 8, 4)),
        )
        for i, (minutes, et, is_host, severity, score) in enumerate(events):
            message = f"（モック）シードイベント: {et}"
            if score is None:
                message = "（モック）ホストと vCenter の接続が切れました。"
                score = final_notable_score(event_type=et, severity=severity, message=message)
            entity_name = "esxi-mock-01" if is_host else "vm-mock-web-01"
            entity_type = "HostSystem" if is_host else "VirtualMachine"
            entity_moid = MOCK_HOST_MOID if is_host else MOCK_VM_MOID
            session.add(
                EventRecord(
                    vcenter_id=vc.id,
                    occurred_at=now - timedelta(minutes=minutes),
                    event_type=et,
                    message=message,
                    severity=severity,
                    entity_name=entity_name,
                    entity_type=entity_type,
                    entity_moid=entity_moid,
                    entities=[EventEntity(
                        vcenter_id=vc.id,
                        role="host" if is_host else "vm",
                        position=0,
                        is_primary=True,
                        entity_name=entity_name,
                        entity_type=entity_type,
                        entity_moid=entity_moid,
                    )],
                    vmware_key=8_000_001 + i,
                    notable_score=score,
                ),
            )
        # 障害パターンのまとまり（Issue #573）: 同じ naa のデバイスの PDL がインベントリのホスト 2 台、
        # mpx. のデバイスの PDL が 1 台（対象のリンクや影響範囲が空にならないよう、インベントリのホストにする）。
        add_pdl_demo_events(
            session, vc.id, at=now - timedelta(minutes=20),
            shared_hosts=MOCK_HOSTS, local_hosts=MOCK_HOSTS[:1], first_key=8_100_001,
        )
        # クラスタのまとまり（Issue #573 の PR B2）: 1 台目と同じ時刻に、同じクラスタの 2 台目も切断を繰り返す。
        # モックのインベントリのクラスタはホスト 2 台なので、2 台でまとめる。
        second_host, second_name = MOCK_HOSTS[1]
        for i, minutes in enumerate((12, 8, 4)):
            session.add(EventRecord(
                vcenter_id=vc.id,
                occurred_at=now - timedelta(minutes=minutes),
                event_type="vim.event.HostConnectionLostEvent",
                message="（モック）ホストと vCenter の接続が切れました。",
                severity="info",
                entity_name=second_name,
                entity_type="HostSystem",
                entity_moid=second_host,
                entities=[EventEntity(
                    vcenter_id=vc.id, role="host", position=0, is_primary=True,
                    entity_name=second_name, entity_type="HostSystem", entity_moid=second_host,
                )],
                vmware_key=8_200_001 + i,
                notable_score=final_notable_score(
                    event_type="vim.event.HostConnectionLostEvent", severity="info",
                    message="（モック）ホストと vCenter の接続が切れました。",
                ),
            ))

        ds_moid = "datastore-mock-01"
        for i in range(32):
            sampled = now - timedelta(minutes=2 * (31 - i))
            wobble = float(i)
            session.add(
                MetricSample(
                    vcenter_id=vc.id,
                    sampled_at=sampled,
                    entity_type="HostSystem",
                    entity_moid=MOCK_HOST_MOID,
                    entity_name="esxi-mock-01",
                    metric_key="host.cpu.usage_pct",
                    value=30.0 + wobble,
                ),
            )
            session.add(
                MetricSample(
                    vcenter_id=vc.id,
                    sampled_at=sampled,
                    entity_type="HostSystem",
                    entity_moid=MOCK_HOST_MOID,
                    entity_name="esxi-mock-01",
                    metric_key="host.mem.usage_pct",
                    value=40.0 + wobble * 0.5,
                ),
            )
            session.add(
                MetricSample(
                    vcenter_id=vc.id,
                    sampled_at=sampled,
                    entity_type="Datastore",
                    entity_moid=ds_moid,
                    entity_name="mock-datastore",
                    metric_key="datastore.space.used_pct",
                    value=55.0 + wobble * 0.25,
                ),
            )
            session.add(
                MetricSample(
                    vcenter_id=vc.id,
                    sampled_at=sampled,
                    entity_type="Datastore",
                    entity_moid=ds_moid,
                    entity_name="mock-datastore",
                    metric_key="datastore.space.used_bytes",
                    value=float(1_000_000_000_000 + i * 12_500_000),
                ),
            )

        # 平常との比較のデモ。CPU とメモリは、いつもの週より高い（今の時間帯の集計は集計のジョブが作る）。
        await seed_baseline_history(
            session, settings, vc.id, now,
            metrics=(
                DemoMetric(MOCK_HOST_MOID, "esxi-mock-01", "host.cpu.usage_pct", lambda k, hour: 15.0 + k + hour % 3),
                DemoMetric(MOCK_HOST_MOID, "esxi-mock-01", "host.mem.usage_pct", lambda k, hour: 28.0 + k + hour % 2),
            ),
            event_counts={_EVENT_TYPES[0]: 1},
        )

        for rule in (
            AlertRule(
                name="mock-demo-event-score",
                rule_type="event_score",
                is_enabled=True,
                alert_level="warning",
                config={"threshold": 40, "cooldown_minutes": 15},
            ),
            # 対象ごとに発火するルール（Issue #576）。行は評価が、上のイベントから対象ごとに作る。
            AlertRule(
                name="mock-demo-event-score-by-entity",
                rule_type="event_score",
                is_enabled=True,
                alert_level="warning",
                config={"threshold": 40, "cooldown_minutes": 15, "key_by": "entity"},
            ),
            AlertRule(
                name="mock-demo-event-pattern",
                rule_type="event_pattern",
                is_enabled=True,
                alert_level="error",
                config={"pattern_ids": ["host-conn-flapping"], "cooldown_minutes": 10},
            ),
            # 状態のアラート（Issue #576）。行は評価が、模擬の同期が記録した時刻と NTP の値から作る（2 回の同期の後）。
            AlertRule(
                name="mock-demo-entity-state",
                rule_type="entity_state",
                is_enabled=True,
                alert_level="warning",
                config={"conditions": [*TIME_CONDITIONS, MOUNT_CONDITION]},
            ),
            # 期限（PR C2）。模擬の同期が、切れた証明書のホストと、期限の近い評価版のライセンスを記録する。
            AlertRule(
                name="mock-demo-entity-state-expiry",
                rule_type="entity_state",
                is_enabled=True,
                alert_level="warning",
                config={"conditions": list(EXPIRY_CONDITIONS)},
            ),
            # センサー（PR C4）。模擬の同期が、時刻の枠が奇数の間だけ、1 台目のホストのファンを黄にする。
            AlertRule(
                name="mock-demo-entity-state-sensor",
                rule_type="entity_state",
                is_enabled=True,
                alert_level="warning",
                config={"conditions": [SENSOR_CONDITION], "sensor_level": "yellow"},
            ),
            # 平常との比較（PR D1）。上の切断のイベント（6 件）が 1 つの時間帯に 5 件以上入れば、過去の週には無いので発火する。
            AlertRule(
                name="mock-demo-baseline-unusual",
                rule_type="baseline_unusual",
                is_enabled=True,
                alert_level="warning",
                config={},
            ),
        ):
            existing_id = await session.scalar(select(AlertRule.id).where(AlertRule.name == rule.name))
            if existing_id is None:
                session.add(rule)

        logger.info("MOCK_MODE seed inserted demo data for %s", _MOCK_VC_NAME)
