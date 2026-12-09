"""``SCREENSHOT_E2E_SEED`` 時のドキュメント用 DB シード。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import asyncssh
import pytest
from sqlalchemy import delete, func, select, update

from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertRule,
    DiagnosticTarget,
    DigestRecord,
    EventRecord,
    EventTypeGuide,
    IncidentTimelineManualSnapshot,
    InventoryConfigDiff,
    InventoryConfigState,
    InventorySyncState,
    LogPattern,
    LogPatternBackfillState,
    LogPatternBaseline,
    LogRecord,
    MetricSample,
    SSHConnection,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.dev.screenshot_e2e_seed import run_screenshot_e2e_seed_if_enabled
from vcenter_event_assistant.main import create_app
from vcenter_event_assistant.services.log_patterns.ledger import is_past_warmup
from vcenter_event_assistant.services.log_patterns.masking import MASK_VERSION
from vcenter_event_assistant.settings import Settings, get_settings
from vcenter_event_assistant.settings_binding import bind_settings


@pytest.mark.asyncio
async def test_screenshot_e2e_seed_inserts_rows_and_api_exposes_guide(
    monkeypatch: pytest.MonkeyPatch,
    open_client,
) -> None:
    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()

    async with session_scope() as session:
        n_vc = (await session.execute(select(func.count()).select_from(VCenter))).scalar_one()
        n_g = (await session.execute(select(func.count()).select_from(EventTypeGuide))).scalar_one()
        n_ev = (await session.execute(select(func.count()).select_from(EventRecord))).scalar_one()
        n_m = (await session.execute(select(func.count()).select_from(MetricSample))).scalar_one()
        n_logs = (await session.execute(select(func.count()).select_from(LogRecord))).scalar_one()
        n_d = (await session.execute(select(func.count()).select_from(DigestRecord))).scalar_one()
        n_rules = (await session.execute(select(func.count()).select_from(AlertRule))).scalar_one()
        n_hist = (await session.execute(select(func.count()).select_from(AlertHistory))).scalar_one()
    assert n_vc == 1
    assert n_g == 3
    assert n_ev == 16
    assert n_m >= 1
    assert n_logs == 7
    assert n_d == 1
    assert n_rules == 1
    assert n_hist == 1

    app = create_app()
    async with open_client(app=app) as ac:
        resp = await ac.get("/api/events?limit=20")
        unresolved = await ac.get("/api/incidents")
        resolved = await ac.get("/api/incidents?status=resolved")
        assert unresolved.status_code == resolved.status_code == 200
        [unresolved_row] = unresolved.json()["items"]
        [resolved_row] = resolved.json()["items"]
        assert unresolved.json()["total"] == resolved.json()["total"] == 1
        assert unresolved_row["status"] == "monitoring"
        assert resolved_row["status"] == "resolved"
        for row in (unresolved_row, resolved_row):
            response = await ac.get(f"/api/incidents/{row['id']}")
            assert response.status_code == 200
            detail = response.json()
            assert detail["events"]
            assert any(entry["kind"] == "note" for entry in detail["entries"])
            [link] = [entry for entry in detail["entries"] if entry["kind"] == "link"]
            assert f"イベント {len(detail['events'])} 件を追加しました。" in link["body"]
            if row["status"] == "monitoring":
                [change] = [entry for entry in detail["entries"] if entry["kind"] == "change"]
                assert change["body"] == "状態を「対応中」から「様子見」に変えました。"
                assert detail["alerts"] and "通知 1 件を追加しました。" in link["body"]
                [snapshot] = detail["snapshots"]
                assert snapshot["has_result"]
                assert "スナップショット 1 件を追加しました。" in link["body"]
        now = datetime.now(timezone.utc)
        history = await ac.get(
            "/api/alarms/history",
            params={"from": (now - timedelta(hours=1)).isoformat(), "to": now.isoformat()},
        )
        assert history.status_code == 200
        body = history.json()
        assert len(body["items"]) == 4
        assert (body["red_count"], body["yellow_count"]) == (3, 1)
        [open_row] = [row for row in body["items"] if row["state"] == "open_unknown"]
        last_seen = datetime.fromisoformat(open_row["last_seen_at"].replace("Z", "+00:00"))
        assert timedelta(minutes=10) <= now - last_seen <= timedelta(minutes=15)
        assert sorted(row["state"] for row in body["items"]) == [
            "cleared", "cleared", "open_unknown", "unknown",
        ]
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) >= 1
    with_guide = [x for x in items if x.get("type_guide")]
    assert len(with_guide) >= 1
    assert with_guide[0]["type_guide"]["general_meaning"]


@pytest.mark.asyncio
async def test_screenshot_e2e_seed_skipped_without_env() -> None:
    await run_screenshot_e2e_seed_if_enabled()
    async with session_scope() as session:
        n_vc = (await session.execute(select(func.count()).select_from(VCenter))).scalar_one()
    assert n_vc == 0


@pytest.mark.asyncio
async def test_screenshot_e2e_seed_fills_timeline_with_all_four_kinds(
    monkeypatch: pytest.MonkeyPatch,
    open_client,
) -> None:
    """既定の期間（直近 1 時間）のタイムラインに、4 種類の出来事とメトリクスの超過区間が出る。"""
    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()

    # 起動から 5 分経って開いても、直近 1 時間にデモ行が残る。
    now = datetime.now(timezone.utc) + timedelta(minutes=5)
    period = {
        "from": (now - timedelta(hours=1)).isoformat(),
        "to": (now + timedelta(minutes=1)).isoformat(),
    }
    app = create_app()
    async with open_client(app=app) as ac:
        resp = await ac.post("/api/incident-timeline/view", json=period)
        logs_resp = await ac.get("/api/logs/patterns", params=period)
    assert logs_resp.status_code == 200
    groups = logs_resp.json()
    assert len(groups["items"]) >= 2
    assert groups["pending_count"] == 0
    assert resp.status_code == 200
    body = resp.json()
    highlights = body["highlights"]
    assert not highlights["log_patterns_backfill_pending"]
    first_warnings = highlights["new_log_patterns"]
    assert first_warnings
    [retry] = [item for item in first_warnings if item["max_severity_rank"] == 2]
    assert retry["count"] == 2
    [retry_group] = [item for item in groups["items"] if item["pattern_key"] == retry["pattern_key"]]
    assert retry_group["count"] == 3
    items = body["items"]
    kinds = {i["kind"] for i in items}
    assert kinds == {"event", "alert", "metric", "log"}
    assert body["omitted_sources"] == []
    [pattern] = [p for p in body["highlights"]["detected_patterns"] if p["pattern_id"] != "pdl"]
    assert (pattern["pattern_id"], pattern["entity_name"], pattern["event_count"]) == (
        "host-conn-flapping", "demo-esxi-01", 3,
    )
    # 同じ naa のデバイスの PDL が 2 台で 1 つのまとまり、mpx. の PDL は単独（Issue #573）。
    pattern_rows = body["highlights"]["detected_pattern_rows"]
    [group] = [row["group"] for row in pattern_rows if row["kind"] == "group"]
    assert (group["pattern_id"], group["host_count"]) == ("pdl", 2)
    assert [
        row["detection"]["entity_name"] for row in pattern_rows
        if row["kind"] == "detection" and row["detection"]["pattern_id"] == "pdl"
    ] == ["demo-esxi-01"]

    metrics = [i for i in items if i["kind"] == "metric"]
    assert sorted(m["title"] for m in metrics) == [
        "CPU 使用率がしきい値（80%）を超過",
        "メモリ使用率がしきい値（85%）を超過",
    ]
    # 期間内で始まって終わる区間（期間の端で続いていない）
    for m in metrics:
        assert "継続" not in (m.get("detail") or "")

    events = [i for i in items if i["kind"] == "event"]
    assert all(e["entity_name"] for e in events)
    disconnects = [e for e in events if e["ref"]["event_type"] == "vim.event.HostConnectionLostEvent"]
    assert sum(e["count"] for e in disconnects) == 3
    assert {e["score"] for e in disconnects} == {40}
    changes = body["highlights"]["config_changes"]
    assert [(c["kind"], c["entity_name"], c["event_count"]) for c in changes] == [
        ("vm_reconfigure", "demo-vm-01", 2),
        ("maintenance_exit", "demo-esxi-01", 1),
        ("maintenance_enter", "demo-esxi-01", 1),
    ]
    assert changes[0]["user_names"] == ["demo-operator"]
    assert changes[0]["event_types"] == [
        "vim.event.VmReconfiguredEvent", "task.success.VirtualMachine.reconfigure"
    ]
    [incident] = [e for e in events if e["ref"]["event_type"] == "vim.event.ScreenshotDemoEventC"]
    assert changes[0]["last_utc"] < incident["timestamp_utc"]
    change_times = {e["timestamp_utc"] for e in events if e["config_change_kind"]}
    assert change_times.isdisjoint(
        e["timestamp_utc"] for e in events if not e["config_change_kind"]
    )
    async with session_scope() as session:
        rows = list(await session.scalars(
            select(EventRecord).where(EventRecord.id.in_(changes[0]["event_ids"]))
        ))
    assert {row.collector_id for row in rows} == {"builtin.vcenter.events", "builtin.vcenter.tasks"}
    assert rows[0].chain_id is not None and rows[0].chain_id == rows[1].chain_id
    # 同じ種別・同じ対象の連続は 1 行にまとまる
    assert [e["count"] for e in events].count(2) == 1
    logs = [i for i in items if i["kind"] == "log"]
    assert sorted(log["count"] for log in logs) == [1, 3]
    assert any(b["metric_breach"] > 0 for b in body["overview"])
    assert any(b["log_error"] > 0 for b in body["overview"])


@pytest.mark.asyncio
async def test_screenshot_e2e_seed_inventory_history(monkeypatch) -> None:
    from vcenter_event_assistant.db.models import (
        InventoryObject,
        InventoryRelation,
        InventorySyncRun,
        InventorySyncState,
    )
    from vcenter_event_assistant.mocks.mock_inventory import mock_inventory

    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()
    async with session_scope() as session:
        # この変更より前にシードした DB を再現する。
        for model in (
            InventorySyncState,
            InventoryConfigDiff,
            InventoryConfigState,
            InventorySyncRun,
            InventoryRelation,
            InventoryObject,
        ):
            await session.execute(delete(model))
    await run_screenshot_e2e_seed_if_enabled()
    await run_screenshot_e2e_seed_if_enabled()
    async with session_scope() as session:
        state = (await session.scalars(select(InventorySyncState))).one()
        vc = await session.get(VCenter, state.vcenter_id)
        current = mock_inventory(
            state.last_success_at.replace(tzinfo=timezone.utc), vcenter_name=vc.name
        )
        collected = set(await session.scalars(select(InventoryObject.moid)))
        event_targets = set(await session.scalars(select(EventRecord.entity_moid)))
        metric_targets = set(await session.scalars(select(MetricSample.entity_moid)))
        assert event_targets | metric_targets <= collected
        assert state.instance_uuid == current.instance_uuid
        rows = (await session.scalars(select(InventoryRelation))).all()
        closed = [r for r in rows if r.valid_to is not None]
        assert len(closed) == 1 and closed[0].kind == "vm_host"
        assert state.first_success_at == closed[0].valid_from
        assert state.first_success_at < await session.scalar(
            select(func.min(EventRecord.occurred_at))
        )
        assert closed[0].parent_moid == "host-9001"
        vm_host = next(
            row
            for row in rows
            if row.kind == "vm_host"
            and row.child_moid == "vm-9001"
            and row.valid_to is None
        )
        assert vm_host.parent_moid == "host-9002"
        assert closed[0].valid_to == vm_host.valid_from
        later = state.last_success_at.replace(tzinfo=timezone.utc) + timedelta(
            minutes=30
        )
        assert (
            mock_inventory(later, vcenter_name=vc.name).relations == current.relations
        )
        assert {
            (r.kind, r.child_moid, r.parent_moid) for r in rows if r.valid_to is None
        } == current.relations
        runs = (await session.scalars(select(InventorySyncRun.observed_at))).all()
        assert state.last_success_at in runs



async def test_screenshot_seed_log_patterns(monkeypatch) -> None:
    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()
    await run_screenshot_e2e_seed_if_enabled()
    async with session_scope() as session:
        state = await session.get(LogPatternBackfillState, MASK_VERSION)
        logs = (await session.scalars(select(LogRecord))).all()
        ledger = (await session.scalars(select(LogPattern))).all()
        assert state.last_id == state.upper_id == state.pending_upper_id == max(log.id for log in logs)
        assert sum(pattern.total_count for pattern in ledger) == len(logs)
        assert {log.pattern_key for log in logs} == {pattern.pattern_key for pattern in ledger}
        [new_warning] = [pattern for pattern in ledger if pattern.max_severity_rank == 2]
        assert new_warning.total_count == 3
        assert new_warning.first_seen_at < new_warning.warning_first_seen_at
        incident = await session.scalar(select(EventRecord).where(EventRecord.notable_score == 85))
        assert new_warning.warning_first_seen_at < incident.occurred_at
        baseline = await session.get(LogPatternBaseline, (
            new_warning.vcenter_id, new_warning.warning_first_source_id, new_warning.log_kind, MASK_VERSION,
        ))
        assert is_past_warmup(new_warning.warning_first_seen_at, baseline.started_at,
                              state.completed_at, Settings().log_pattern_warmup_days)


async def test_screenshot_diagnostic_demo_uses_mock_target_and_saved_outputs(monkeypatch, open_client) -> None:
    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()

    # 診断を有効にしても、モックモードでなければ撮影用の接続先を入れない。
    monkeypatch.setenv("VEA_DIAGNOSTICS_ENABLED", "true")
    monkeypatch.setenv("VEA_SECRET_KEY", "screenshot-test")
    monkeypatch.setenv("MOCK_MODE", "0")
    get_settings.cache_clear()
    bind_settings(get_settings())
    await run_screenshot_e2e_seed_if_enabled()
    async with open_client() as client:
        assert (await client.get("/api/diagnostics/targets")).json() == []

    # 撮影用 DB が既にある場合にも、診断の例を一度だけ追加する。
    monkeypatch.setenv("MOCK_MODE", "1")
    get_settings.cache_clear()
    bind_settings(get_settings())
    await run_screenshot_e2e_seed_if_enabled()
    await run_screenshot_e2e_seed_if_enabled()

    async with open_client(username="demo-admin") as client, open_client("viewer") as viewer:
        incidents = (await viewer.get("/api/incidents", params={"q": "デモ: 診断コマンド"})).json()
        [incident] = incidents["items"]
        path = f"/api/incidents/{incident['id']}"
        [candidate] = (await viewer.get(f"{path}/procedures")).json()
        assert candidate["procedure"]["pattern_id"] == "nic-link-flapping"
        assert candidate["reasons"][0]["kind"] == "event"

        [target] = (await client.get("/api/diagnostics/targets")).json()
        assert target["host_moid"] == "mock-esxi"
        assert candidate["target"] == {"id": target["id"], "host_name": "mock-esxi.local"}
        hosts = await client.get(f"/api/diagnostics/vcenters/{target['vcenter_id']}/hosts")
        assert target["host_moid"] in {host["id"] for host in hosts.json()}

        detail = (await viewer.get(path)).json()
        assert [entry["kind"] for entry in detail["entries"]].count("diagnostic") == 2
        runs = detail["diagnostic_runs"]
        assert {(run["status"], run["exit_status"]) for run in runs} == {("succeeded", 0), ("failed", 1)}
        [truncated] = [run for run in runs if run["stdout_truncated"]]
        assert "stdout" not in truncated
        output = (await viewer.get(f"{path}/diagnostic-runs/{truncated['id']}")).json()
        assert len(output["stdout"].encode("utf-8")) == 65_536
        assert output["stdout_truncated"] and output["executed"] is True
        assert {entry["body"] for entry in detail["entries"] if entry["kind"] == "diagnostic"} == {
            "診断「ホスト名」を mock-esxi.local で実行した（終了コード 0）",
            "診断「NIC の統計」を mock-esxi.local で実行した（終了コード 1）",
        }

        run_path = f"/api/diagnostics/incidents/{incident['id']}/runs"
        payload = {"target_id": target["id"], "params": {"vmnic": "vmnic0"}, "command": {"builtin": "esxi.nic-stats"}}
        response = await client.post(f"{run_path}/preview", json=payload)
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["ssh_host"] == "mock-esxi.local"
        assert preview["ssh_username"] == "demo-diagnostics"
        assert len(preview["fingerprint"]) == 64

        response = await client.post(run_path, json={**payload, "fingerprint": preview["fingerprint"]})
        assert response.status_code == 200, response.text
        run = response.json()
        assert run["status"] == "succeeded"
        assert run["executed"] is False
        assert run["command_line"] == preview["command_line"]


@pytest.mark.parametrize("existing", [
    "対象の手動登録", "インシデント削除", "対象も削除", "接続先も削除", "対象だけ削除", "未承認の接続先",
])
async def test_screenshot_diagnostics_seed_reuses_existing_rows(monkeypatch, open_client, existing):
    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    monkeypatch.setenv("MOCK_MODE", "1")
    monkeypatch.setenv("VEA_DIAGNOSTICS_ENABLED", "false")
    monkeypatch.setenv("VEA_SECRET_KEY", "screenshot-test")
    get_settings.cache_clear()
    bind_settings(get_settings())
    await run_screenshot_e2e_seed_if_enabled()
    monkeypatch.setenv("VEA_DIAGNOSTICS_ENABLED", "true")
    get_settings.cache_clear()
    bind_settings(get_settings())
    base = "/api/diagnostics"

    async with open_client() as client:
        if existing == "対象の手動登録":
            [vc] = (await client.get("/api/vcenters")).json()
            key = asyncssh.generate_private_key("ssh-ed25519").export_private_key("openssh").decode()
            credential = (await client.post(f"{base}/ssh/credentials", json={
                "name": "デモ手動登録の鍵", "private_key": key,
            })).json()
            connection = (await client.post(f"{base}/ssh/connections", json={
                "name": "デモ手動登録の接続先", "host": "manual.demo.invalid", "username": "demo-manual",
                "credential_id": credential["id"],
            })).json()
            response = await client.post(f"{base}/targets", json={
                "vcenter_id": vc["id"], "product": "esxi", "host_moid": "mock-esxi",
                "host_name": "デモ手動登録の対象", "ssh_connection_id": connection["id"],
            })
            assert response.status_code in (200, 201), response.text
            target = response.json()
        else:
            await run_screenshot_e2e_seed_if_enabled()
            [target] = (await client.get(f"{base}/targets")).json()
            [connection] = (await client.get(f"{base}/ssh/connections")).json()
            [credential] = (await client.get(f"{base}/ssh/credentials")).json()
            [incident] = (await client.get("/api/incidents", params={"q": "デモ: 診断コマンド"})).json()["items"]
            if existing != "対象だけ削除":
                assert (await client.delete(f"/api/incidents/{incident['id']}")).status_code == 204
            async with session_scope() as session:
                if existing in {"対象も削除", "接続先も削除", "対象だけ削除", "未承認の接続先"}:
                    await session.execute(delete(DiagnosticTarget))
                if existing == "接続先も削除":
                    await session.execute(delete(SSHConnection))
                if existing == "未承認の接続先":
                    await session.execute(update(SSHConnection).values(approved_key=None))
                if existing == "インシデント削除":
                    await session.execute(update(EventRecord).where(
                        EventRecord.vmware_key == 9_004_001,
                    ).values(occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
            if existing == "未承認の接続先":
                [connection] = (await client.get(f"{base}/ssh/connections")).json()

        await run_screenshot_e2e_seed_if_enabled()
        await run_screenshot_e2e_seed_if_enabled()
        [seeded_target] = (await client.get(f"{base}/targets")).json()
        [seeded_connection] = (await client.get(f"{base}/ssh/connections")).json()
        [seeded_credential] = (await client.get(f"{base}/ssh/credentials")).json()
        assert seeded_credential["id"] == credential["id"]
        if existing != "接続先も削除":
            assert seeded_connection == connection
        if existing in {"対象の手動登録", "インシデント削除"}:
            assert seeded_target == target

        [seeded_incident] = (await client.get("/api/incidents", params={"q": "デモ: 診断コマンド"})).json()["items"]
        detail = (await client.get(f"/api/incidents/{seeded_incident['id']}")).json()
        assert len(detail["diagnostic_runs"]) == 2
        assert {run["ssh_host"] for run in detail["diagnostic_runs"]} == {"mock-esxi.local"}
        if existing == "対象だけ削除":
            assert seeded_incident["id"] == incident["id"]
            [candidate] = (await client.get(f"/api/incidents/{incident['id']}/procedures")).json()
            assert candidate["target"]["id"] == seeded_target["id"]
        if existing == "インシデント削除":
            [event] = detail["events"]
            assert detail["started_at"] == event["occurred_at"]
        if existing == "未承認の接続先":
            preview = await client.post(f"/api/diagnostics/incidents/{seeded_incident['id']}/runs/preview", json={
                "target_id": seeded_target["id"], "params": {}, "command": {"builtin": "esxi.hostname"},
            })
            assert preview.status_code == 409
            assert preview.headers["X-VEA-Error-Code"] == "diagnostic_host_key_unapproved"


async def test_screenshot_e2e_seed_config_history_matches_first_mock_observation(monkeypatch):
    from vcenter_event_assistant.auth.timeutil import as_utc
    from vcenter_event_assistant.collectors.config_values import value_hash
    from vcenter_event_assistant.mocks.mock_inventory import (
        SCREENSHOT_VCENTER_NAME,
        mock_inventory,
        mock_inventory_config,
    )
    from vcenter_event_assistant.services.inventory_config import config_baselines, persist_inventory_config

    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()
    await run_screenshot_e2e_seed_if_enabled()
    async with session_scope() as session:
        vc = (await session.scalars(select(VCenter).where(VCenter.name == SCREENSHOT_VCENTER_NAME))).one()
        state = await session.get(InventorySyncState, vc.id)
        rows = (await session.scalars(select(InventoryConfigDiff).order_by(InventoryConfigDiff.id))).all()
        assert {
            (row.entity_name, row.category, row.attribute, row.element_label, row.old_value, row.new_value)
            for row in rows
        } == {
            ("demo-vm-01", "vm_config", "num_cpu", None, "2", "4"),
            ("demo-vm-01", "vm_config", "memory_mb", None, "4096", "8192"),
            ("demo-esxi-01", "host_portgroup", "vlan_id", "VM Network", "10", "20"),
        }
        reconfigured = (await session.scalars(select(EventRecord.occurred_at).where(
            EventRecord.chain_id == 9_003_001
        ))).all()
        assert len(reconfigured) == 2
        for row in rows:
            assert state.config_first_success_at < row.observed_at <= state.config_last_success_at
            if row.moid == "vm-9001":
                assert all(row.changed_after < at < row.observed_at for at in reconfigured)
        snapshot = (await session.scalars(select(IncidentTimelineManualSnapshot))).first()
        cards = snapshot.result_payload["highlights"]["config_changes"]
        maintenance = [card for card in cards if card["kind"] in {"maintenance_enter", "maintenance_exit"}]
        assert {card["kind"] for card in maintenance} == {"maintenance_enter", "maintenance_exit"}
        assert all(as_utc(state.config_first_success_at) < datetime.fromisoformat(card["first_utc"]) for card in maintenance)
        assert all(card["diffs"] == [] and card["diffs_total"] == 0 for card in maintenance)
        with_diffs = [card for card in cards if card["diffs"]]
        assert len(with_diffs) == 1
        assert {diff["attribute"] for diff in with_diffs[0]["diffs"]} == {"num_cpu", "memory_mb"}

        at = as_utc(state.config_last_success_at) + timedelta(minutes=30)
        inventory = mock_inventory(at, vcenter_name=vc.name)
        full = mock_inventory_config(at, observation=inventory, vcenter_name=vc.name)
        saved = {
            (row.moid, row.category): (row.value, row.value_hash, row.change_version)
            for row in await session.scalars(select(InventoryConfigState))
        }
        assert saved == {
            (moid, category): (value, value_hash(value), full.change_versions.get(moid))
            for (moid, category), value in full.values.items()
        }
        instance, baselines = await config_baselines(session, vc.id)
        assert state.config_instance_uuid == instance == inventory.instance_uuid
        first = mock_inventory_config(at, observation=inventory, vcenter_name=vc.name, baselines=baselines)
        assert first.unchanged_vms == full.change_versions.keys()
        await persist_inventory_config(session, vc.id, first)
        await session.flush()
        assert list(await session.scalars(select(InventoryConfigDiff).order_by(InventoryConfigDiff.id))) == rows


async def test_screenshot_e2e_seed_backfills_config_for_existing_demo(monkeypatch):
    from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewRequest
    from vcenter_event_assistant.auth.timeutil import as_utc
    from vcenter_event_assistant.dev import screenshot_e2e_seed
    from vcenter_event_assistant.mocks.mock_inventory import SCREENSHOT_VCENTER_NAME
    from vcenter_event_assistant.services.incident_timeline_view import build_incident_timeline_view

    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()
    async with session_scope() as session:
        vc = (await session.scalars(select(VCenter).where(VCenter.name == SCREENSHOT_VCENTER_NAME))).one()
        vcenter_id = vc.id
        original = await session.get(InventorySyncState, vcenter_id)
        first_success = as_utc(original.config_first_success_at)
        last_success = as_utc(original.config_last_success_at)
        # PR C より前に投入されたデモを再現する。イベントと関係の収集記録は残す。
        await session.execute(delete(InventoryConfigDiff))
        await session.execute(delete(InventoryConfigState))
        await session.execute(update(InventorySyncState).where(InventorySyncState.vcenter_id == vcenter_id).values(
            config_instance_uuid=None, config_first_success_at=None, config_last_success_at=None,
            config_last_started_at=None, config_object_count=None, config_deferred_count=None,
        ))

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return (last_success + timedelta(hours=2)).astimezone(tz)

    monkeypatch.setattr(screenshot_e2e_seed, "datetime", Later)
    await run_screenshot_e2e_seed_if_enabled()
    await run_screenshot_e2e_seed_if_enabled()

    async with session_scope() as session:
        state = await session.get(InventorySyncState, vcenter_id)
        assert as_utc(state.config_first_success_at) == first_success
        assert as_utc(state.config_last_success_at) == last_success
        rows = (await session.scalars(select(InventoryConfigDiff))).all()
        assert sorted(row.attribute for row in rows) == ["memory_mb", "num_cpu", "vlan_id"]
        request = IncidentTimelineViewRequest(
            from_time=first_success - timedelta(minutes=5), to_time=last_success,
            vcenter_id=vcenter_id, sources=["event"],
        )
        result = await build_incident_timeline_view(session, request, owner_key="screenshot-seed-test")

    cards = {card.kind: card for card in result.highlights.config_changes}
    for kind in ("maintenance_enter", "maintenance_exit"):
        assert cards[kind].first_utc > first_success
        assert cards[kind].diffs == []
    assert {diff.attribute for diff in cards["vm_reconfigure"].diffs} == {"num_cpu", "memory_mb"}
    assert cards["vm_reconfigure"].diffs_total == 2


@pytest.mark.asyncio
async def test_screenshot_e2e_seed_shows_baseline_comparison(
    monkeypatch: pytest.MonkeyPatch,
    open_client,
) -> None:
    """過去の週の集計が入り、タイムラインに平常から外れた指標が、グラフの API に帯が出る。"""
    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()

    now = datetime.now(timezone.utc) + timedelta(minutes=5)
    period = {"from": (now - timedelta(hours=1)).isoformat(), "to": (now + timedelta(minutes=1)).isoformat()}
    app = create_app()
    async with open_client(app=app) as ac:
        resp = await ac.post("/api/incident-timeline/view", json=period)
        assert resp.status_code == 200
        highlights = resp.json()["highlights"]
        assert highlights["baseline_status"] == "ok"
        unusual = {(m["entity_name"], m["metric_key"]) for m in highlights["unusual_metrics"]}
        assert ("demo-esxi-01", "host.cpu.usage_pct") in unusual
        assert ("demo-esxi-02", "host.cpu.usage_pct") not in unusual
        item = next(m for m in highlights["unusual_metrics"] if m["entity_name"] == "demo-esxi-01")
        band = await ac.get("/api/metrics/baseline", params={
            "vcenter_id": item["vcenter_id"], "entity_moid": item["entity_moid"],
            "metric_key": "host.cpu.usage_pct",
            "from": (now - timedelta(hours=24)).isoformat(), "to": now.isoformat(),
        })
    assert band.status_code == 200
    assert len(band.json()["points"]) >= 20


@pytest.mark.asyncio
async def test_screenshot_top_vms_include_ranked_samples_on_the_host(monkeypatch, open_client) -> None:
    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()

    async with open_client(app=create_app()) as ac:
        [vc] = (await ac.get("/api/vcenters")).json()
        now = datetime.now(timezone.utc)
        response = await ac.get("/api/inventory/top-vms", params={
            "vcenter_id": vc["id"],
            "host_moid": "host-9002",
            "from": (now - timedelta(hours=1)).isoformat(),
            "to": now.isoformat(),
        })
        assert response.status_code == 200
        body = response.json()
        assert body["is_host"] is True
        assert {peak["metric_key"]: peak["peak_value"] for peak in body["host_peaks"]} == {
            "host.cpu.usage_pct": 44.0,
            "host.cpu.ready_pct": 6.25,
            "host.mem.state": 2,
            "host.disk.max_latency_ms": 32.5,
        }
        assert [group["metric_key"] for group in body["metrics"]] == [
            "vm.cpu.costop_pct", "vm.cpu.ready_pct", "vm.disk.latency_ms",
            "vm.mem.balloon_bytes", "vm.mem.swapped_bytes",
        ]
        for group in body["metrics"]:
            assert [(vm["name"], vm["points"]) for vm in group["vms"]] == [
                ("demo-vm-01", 4), ("demo-vm-04", 3),
            ]

        vm = await ac.get("/api/metrics", params={
            "vcenter_id": vc["id"], "entity_moid": "vm-9001", "metric_key": "vm.cpu.ready_pct",
        })
        assert vm.status_code == 200
        points = vm.json()["points"]
        assert [row["entity_moid"] for row in points] == ["vm-9001"] * 4
        times = sorted(datetime.fromisoformat(row["sampled_at"]) for row in points)
        assert [right - left for left, right in zip(times, times[1:], strict=False)] == [
            timedelta(minutes=5), timedelta(minutes=10), timedelta(minutes=5),
        ]


async def test_screenshot_e2e_seed_entity_states_have_current_values_and_one_change(monkeypatch):
    """PR E（状態の API と画面）の画面写真のため、今の値と変化を 1 つ入れる（Issue #564）。"""
    import json

    from vcenter_event_assistant.auth.timeutil import as_utc
    from vcenter_event_assistant.db.models import InventoryEntityState, InventoryEntityStateChange
    from vcenter_event_assistant.mocks.mock_inventory import (
        SCREENSHOT_HOSTS,
        SCREENSHOT_VCENTER_NAME,
        SCREENSHOT_VMS,
        mock_entity_states,
        mock_inventory,
    )
    from vcenter_event_assistant.services.entity_state import persist_entity_states

    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()
    # 既存のデモの補いの経路でも、2 回目は何も足さない。
    await run_screenshot_e2e_seed_if_enabled()
    async with session_scope() as session:
        vc = (await session.scalars(select(VCenter).where(VCenter.name == SCREENSHOT_VCENTER_NAME))).one()
        state = await session.get(InventorySyncState, vc.id)
        rows = (await session.scalars(select(InventoryEntityState))).all()
        # ホストは 8 キー（時刻と NTP、証明書を含む）。1 台目だけがセンサー 3 つとハードウェアの状態 2 つを持ち、
        # データストアは 2 つ。vCenter 単位の対象（ServiceInstance）は、ライセンス 2 つ（vCenter と
        # 1 台目のホストの評価版）・ライセンスの数のまとめ・vCenter の証明書の 4 行（Issue #565 の 2 つ目）。
        assert len(rows) == len(SCREENSHOT_VMS) * 4 + len(SCREENSHOT_HOSTS) * 8 + 5 + 2 + 4
        change, fan = (
            await session.scalars(
                select(InventoryEntityStateChange).order_by(InventoryEntityStateChange.key.desc())
            )
        ).all()
        assert (change.entity_name, change.key, change.kind) == ("demo-vm-02", "vm.snapshots", "change")
        # 1 台目のホストのファンが黄から緑に戻った変化（Issue #561）。
        assert (fan.entity_name, fan.key, fan.kind) == ("demo-esxi-01", "host.sensor", "change")
        assert json.loads(fan.old_value)["health"] == "yellow"
        assert json.loads(fan.new_value)["health"] == "green"
        assert json.loads(change.old_value)["count"] == 0
        assert json.loads(change.new_value)["count"] == 1
        assert as_utc(state.state_first_success_at) < as_utc(change.observed_at) <= as_utc(state.state_last_success_at)
        assert state.state_instance_uuid == state.instance_uuid

        # 後のモックの収集（同じ値）は、変化を足さない。
        at = as_utc(state.state_last_success_at) + timedelta(minutes=30)
        later = mock_entity_states(at, observation=mock_inventory(at, vcenter_name=vc.name), vcenter_name=vc.name)
        later.started_at = later.observed_at = at
        await persist_entity_states(session, vc.id, later)
        await session.flush()
        assert len((await session.scalars(select(InventoryEntityStateChange))).all()) == 2

    # 状態の API が意味のある応答を返すこと（要注意の VM が 1 台以上、変化が 1 つ以上）。
    from vcenter_event_assistant.services.entity_state_views import (
        get_attention_vms,
        get_entity_state_changes,
    )
    from vcenter_event_assistant.settings import get_settings

    settings = get_settings().model_copy(
        update={"scheduler_enabled": True, "inventory_sync_enabled": True, "inventory_state_enabled": True}
    )
    async with session_scope() as session:
        attention = await get_attention_vms(session, settings, vcenter_id=vc.id, reason=None, cursor=None)
        assert attention is not None and attention.status == "ok"
        stopped = next(item for item in attention.items if item.entity_name == SCREENSHOT_VMS[2][1])
        assert stopped.reasons == ["tools_not_running"] and stopped.carried_over is False
        changes = await get_entity_state_changes(
            session, settings, vcenter_id=vc.id, moid=SCREENSHOT_VMS[1][0],
            from_time=None, to_time=None, cursor=None,
        )
        assert changes is not None and changes.total == 1
        assert changes.items[0].key == "vm.snapshots"


async def test_screenshot_e2e_seed_states_do_not_change_across_utc_midnight(monkeypatch):
    """シードの基準の時刻が UTC の 0 時の直後でも、後のモックの収集は変化を足さない（レビュー A）。

    シードは基準の 55 分前と 25 分前に保存するので、基準が 00:20 なら前の日の 23:25・23:55、
    後の収集は 00:25 になり、間に 0 時が入る。
    """
    from vcenter_event_assistant.auth.timeutil import as_utc
    from vcenter_event_assistant.db.models import InventoryEntityStateChange
    from vcenter_event_assistant.dev import screenshot_e2e_seed
    from vcenter_event_assistant.mocks.mock_inventory import (
        SCREENSHOT_VCENTER_NAME,
        mock_entity_states,
        mock_inventory,
    )
    from vcenter_event_assistant.services.entity_state import persist_entity_states

    real = datetime.now(timezone.utc)
    base = real.replace(hour=0, minute=20, second=0, microsecond=0)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return base if tz is not None else base.replace(tzinfo=None)

    monkeypatch.setattr(screenshot_e2e_seed, "datetime", Clock)
    monkeypatch.setenv("SCREENSHOT_E2E_SEED", "1")
    await run_screenshot_e2e_seed_if_enabled()
    async with session_scope() as session:
        vc = (await session.scalars(select(VCenter).where(VCenter.name == SCREENSHOT_VCENTER_NAME))).one()
        state = await session.get(InventorySyncState, vc.id)
        last = as_utc(state.state_last_success_at)
        assert last.date() != base.date()
        at = last + timedelta(minutes=30)
        assert at.date() == base.date()
        later = mock_entity_states(at, observation=mock_inventory(at, vcenter_name=vc.name), vcenter_name=vc.name)
        later.started_at = later.observed_at = at
        await persist_entity_states(session, vc.id, later)
        await session.flush()
        changes = (await session.scalars(select(InventoryEntityStateChange))).all()
        assert sorted(change.key for change in changes) == ["host.sensor", "vm.snapshots"]
