"""インシデント単位の調査資料の出力（Issue #548）: 中身、無害化、上限、権限、時刻の書式。"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import threading
from contextlib import ExitStack, suppress
from datetime import datetime, timedelta, timezone
from uuid import UUID
from zipfile import ZipFile

import pytest
from sqlalchemy import event

from vcenter_event_assistant.api.investigation_export import INCIDENT_EXPORT_CONCURRENCY, incident_export_slot
from vcenter_event_assistant.api.routes import incidents as incident_routes
from vcenter_event_assistant.db.models import (
    IncidentAlert,
    IncidentDiagnosticRun,
    IncidentEntry,
    IncidentEvent,
    IncidentLog,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
    LogRecord,
    VCenter,
)
from vcenter_event_assistant.db.session import get_session_factory, session_scope
from vcenter_event_assistant.main import _rate_limit_spec
from vcenter_event_assistant.services.incident_timeline_view import timeline_aggregation_slot

ROOT = "/api/incidents"
ZONE = "America/New_York"
# 2026-11-01 は America/New_York の夏時間の終わり。前は -04:00、後は -05:00 になる。
EDT = datetime(2026, 11, 1, 5, 50, tzinfo=timezone.utc)
EST = datetime(2026, 11, 1, 6, 10, tzinfo=timezone.utc)
VC = UUID("9a56aa1d-aec6-47ed-9801-ba7ff31d944c")
DANGER = "=cmd|' /C calc'!A0\r\n<img src=x onerror=alert(1)> `tick` | pipe \x07\u202e@octocat #1"


def _files(content: bytes) -> dict[str, bytes]:
    with ZipFile(io.BytesIO(content)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _rows(data: bytes) -> list[dict[str, str]]:
    assert data.startswith(b"\xef\xbb\xbf")
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


def _event(incident_id: UUID, index: int, **fields: object) -> IncidentEvent:
    return IncidentEvent(**{
        "incident_id": incident_id, "event_id": index + 1, "vcenter_id": VC, "collector_id": "vcenter_events",
        "vmware_key": index, "vcenter_name": "vc-01", "occurred_at": EDT + timedelta(seconds=index),
        "event_type": "HostConnectionLostEvent", "severity": "error", "notable_score": 70,
        "entity_type": "HostSystem", "entity_name": "esx-01", "entity_moid": "host-1", "user_name": "root",
        "message": f"イベント {index}", "user_comment": None, "added_by": "紐付けた人", "added_at": EST,
        **fields,
    })


def _log(incident_id: UUID, index: int, **fields: object) -> IncidentLog:
    return IncidentLog(**{
        "incident_id": incident_id, "log_id": index + 1, "vcenter_id": VC, "vcenter_name": "vc-01",
        "collector_id": "vcenter_ssh_logs", "source_id": "esx-01", "log_kind": "vmkernel",
        "file_generation": "gen-1", "byte_offset": index * 100, "host": "esx-01.example", "severity": "warning",
        "occurred_at": None, "collected_at": EST, "effective_at": EDT + timedelta(seconds=index),
        "message": f"ログ {index}", "message_truncated": False, "added_by": "紐付けた人", "added_at": EST,
        **fields,
    })


async def _create(client, **body: object) -> dict:
    response = await client.post(ROOT, json={"title": "ストレージ障害", **body})
    assert response.status_code == 201, response.text
    return response.json()["incident"]


async def _seed(incident_id: str) -> None:
    """経過・イベント・通知・ログ・スナップショット・診断の実行を 1 件ずつ以上入れる。"""
    iid = UUID(incident_id)
    async with session_scope() as session:
        session.add(VCenter(id=VC, name="vc-01", host="vc.example", username="u", password="p"))
        snapshot = IncidentTimelineManualSnapshot(
            from_time=EDT, to_time=EST, timestamp_utc=EDT, operator_note="保存した\n結果", result_payload={},
        )
        session.add(snapshot)
        await session.flush()
        # 元の行があるログを 1 件だけ作り、「元の行」の欄が分かれることを確かめる。
        source = LogRecord(
            vcenter_id=VC, collector_id="vcenter_ssh_logs", source_id="esx-01", host="esx-01.example",
            log_kind="vmkernel", file_generation="gen-1", byte_offset=0, collected_at=EST, effective_at=EDT,
            message="元の行",
        )
        session.add(source)
        session.add_all([
            IncidentEntry(incident_id=iid, kind="note", body="1 行目\r\n2 行目 ```\n![p](https://evil.example/p)",
                          author="書いた人", created_at=EDT),
            IncidentEntry(incident_id=iid, kind="change", body="状態を変えました", author="変えた人", created_at=EST),
            IncidentEntry(incident_id=iid, kind="note", body="", author="書いた人", created_at=EST,
                          deleted_by="消した人", deleted_at=EST),
            _event(iid, 0, message=DANGER, user_comment="運用メモの本文"),
            IncidentAlert(
                incident_id=iid, alert_history_id=7, rule_id=3, rule_name="接続の監視", rule_type="event_pattern",
                alert_level="critical", state="firing", context_key=f"{VC}:host-1:apd", occurred_at=EST,
                vcenter_id=VC, vcenter_name="vc-01", entity_moid="host-1", entity_name="esx-01",
                added_by="紐付けた人", added_at=EST,
            ),
            _log(iid, 0, message="本" * 2000, message_truncated=True),
            _log(iid, 1, byte_offset=50, message="+SUM(1)"),
            IncidentSnapshot(incident_id=iid, snapshot_id=snapshot.id, added_by="紐付けた人", added_at=EST),
            IncidentDiagnosticRun(
                incident_id=iid, command_kind="builtin", command_ref="esxi.hostname", command_title="ホスト名",
                command_line="secret-command --password hunter2", executed=True, params={"vmk": "vmk0"},
                target_id=None, product="esxi", host_name="esx-01", ssh_host="10.0.0.99", ssh_port=22,
                ssh_username="diag-user", status="succeeded", exit_status=0, error_code=None,
                stdout="STDOUT-SECRET", stderr="STDERR-SECRET", stdout_truncated=False, stderr_truncated=False,
                elapsed_ms=10, started_at=EDT, finished_at=EST, run_by="診断した人",
            ),
        ])


def _sections(report: str) -> list[str]:
    return re.findall(r"^## (.+)$", report, re.M)


SECTIONS = ["概要", "要約", "経過", "紐付けたイベント", "紐付けた通知", "紐付けたログ", "紐付けたスナップショット", "診断の実行"]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_incident_export_markdown_and_zip(incident_db, open_client):
    async with open_client("operator") as operator, open_client("viewer") as viewer:
        incident = await _create(
            operator, level="warning", assignee="担当者", summary="原因は\nストレージ", started_at=EDT.isoformat(),
        )
        await _seed(incident["id"])
        path = f"{ROOT}/{incident['id']}/export"
        detail = (await viewer.get(f"{ROOT}/{incident['id']}")).json()

        md = await viewer.get(path, params={"format": "md", "time_zone": ZONE})
        assert md.status_code == 200, md.text
        assert md.headers["content-type"] == "text/markdown; charset=utf-8"
        assert md.headers["cache-control"] == "no-store"
        assert re.fullmatch(
            rf'attachment; filename="incident-\d{{8}}-\d{{6}}-{incident["id"][:8]}\.md"',
            md.headers["content-disposition"],
        )
        report = md.text
        assert report.startswith("# インシデント 調査資料\n")
        assert _sections(report) == SECTIONS
        for fragment in (
            "- 件名: ` ストレージ障害 `",
            f"- ID: ` {incident['id']} `",
            "- 状態: 対応中",
            "- 重大度: 警告",
            "- 担当: ` 担当者 `",
            "- 開始の時刻: 2026/11/01 01:50:00 -04:00",
            "（` test-operator `）",
            "- 出力した時刻: ",
            "上限付きの要約です。サポートバンドルの代わりにはなりません。",
            "- 経過: 3 件（メモ 2 件、LLM の文の写し 0 件、削除した行 1 件）",
            "- 紐付けたイベント: 1 件",
            "- 紐付けた通知: 1 件",
            "- 紐付けたログ: 2 件",
            "- 紐付けたスナップショット: 1 件",
            "- 診断の実行: 1 件",
            "```\n原因は\nストレージ\n```",
            # 経過のメモは改行を残し、本文の ``` より長いフェンスに入れる。
            "- 2026/11/01 01:50:00 -04:00 / メモ / ` 書いた人 `\n\n````\n1 行目\n2 行目 ```\n![p](https://evil.example/p)\n````",
            "- 2026/11/01 01:10:00 -05:00 / 項目の変更 / ` 変えた人 `",
            "（` 消した人 ` が 2026/11/01 01:10:00 -05:00 に削除しました）",
            "全 1 件（古い順）",
            "| 2026/11/01 01:50:00 -04:00 | ` error ` | 70 | ` vc-01 ` | ` esx-01 ` | ` HostConnectionLostEvent ` | ` root ` |",
            "` 運用メモの本文 `",
            "| 2026/11/01 01:10:00 -05:00 | ` 接続の監視 ` | ` event_pattern ` | ` critical ` | ` firing ` | ` vc-01 ` | ` esx-01 ` | 削除済み |",
            "| 2026/11/01 01:50:00 -04:00 | ` esx-01.example ` | ` vc-01 ` | ` vmkernel ` | ` warning ` | ` " + "本" * 200 + "… ` | 保存時に切り詰め | あり |",
            "| ` +SUM(1) ` | - | 削除済み |",
            "スナップショットの結果は入れていません。結果は、タイムラインのスナップショットの調査資料の出力で出せます。",
            "| 結果あり | ` 保存した 結果 ` |",
            "| 2026/11/01 01:50:00 -04:00 | ` ホスト名 ` | ` esx-01 ` | 成功 | 0 | - |",
        ):
            assert fragment in report, fragment
        # 診断の出力・コマンドライン・接続先と、出力した人（viewer）の名前は入れない。
        for secret in ("STDOUT-SECRET", "STDERR-SECRET", "hunter2", "10.0.0.99", "diag-user", "test-viewer"):
            assert secret not in report

        archive = await viewer.get(path, params={"format": "zip", "time_zone": ZONE})
        assert archive.status_code == 200
        assert archive.headers["content-type"] == "application/zip"
        assert archive.headers["cache-control"] == "no-store"
        assert re.fullmatch(
            rf'attachment; filename="incident-\d{{8}}-\d{{6}}-{incident["id"][:8]}\.zip"',
            archive.headers["content-disposition"],
        )
        files = _files(archive.content)
        assert sorted(files) == ["alerts.csv", "events.csv", "incident.json", "logs.csv", "report.md"]
        zip_report = files["report.md"].decode()
        assert _sections(zip_report) == SECTIONS

        data = json.loads(files["incident.json"])
        assert data["time_zone"] == ZONE
        assert data["exported_at"].endswith("Z")
        exported = data["incident"]
        [run] = exported.pop("diagnostic_runs")
        assert run == {
            "id": detail["diagnostic_runs"][0]["id"], "command_ref": "esxi.hostname", "command_title": "ホスト名",
            "product": "esxi", "host_name": "esx-01", "status": "succeeded", "exit_status": 0, "error_code": None,
            "started_at": "2026-11-01T05:50:00Z", "finished_at": "2026-11-01T06:10:00Z", "run_by": "診断した人",
        }
        assert exported == {key: value for key, value in detail.items() if key != "diagnostic_runs"}
        for name, content in files.items():
            for secret in ("STDOUT-SECRET", "hunter2", "10.0.0.99", "diag-user", "test-viewer"):
                assert secret.encode() not in content, (name, secret)

        [event] = _rows(files["events.csv"])
        assert event["occurred_at"] == "2026/11/01 01:50:00"
        assert event["occurred_at_utc_offset"] == "-04:00"
        assert event["added_at"] == "2026/11/01 01:10:00"
        assert event["added_at_utc_offset"] == "-05:00"
        assert event["time_zone"] == ZONE
        assert event["message"] == "'" + DANGER
        assert event["user_comment"] == "運用メモの本文"
        assert event["source_exists"] == "false"
        assert event["notable_score"] == "70"
        [alert] = _rows(files["alerts.csv"])
        assert (alert["rule_name"], alert["occurred_at"], alert["occurred_at_utc_offset"]) == (
            "接続の監視", "2026/11/01 01:10:00", "-05:00",
        )
        logs = _rows(files["logs.csv"])
        assert [row["message_truncated"] for row in logs] == ["true", "false"]
        assert [row["source_exists"] for row in logs] == ["true", "false"]
        assert logs[0]["message"] == "本" * 2000
        assert logs[1]["message"] == "'+SUM(1)"
        assert (logs[0]["occurred_at"], logs[0]["occurred_at_utc_offset"]) == ("", "")
        assert (logs[0]["effective_at"], logs[0]["effective_at_utc_offset"]) == ("2026/11/01 01:50:00", "-04:00")


async def test_incident_export_empty_sections_and_utc_default(client):
    incident = await _create(client)
    response = await client.get(f"{ROOT}/{incident['id']}/export", params={"format": "md"})
    assert response.status_code == 200
    report = response.text
    assert _sections(report) == SECTIONS
    assert "- 重大度: -" in report
    assert "- 担当: -" in report
    assert "- 解決の時刻: -" in report
    assert re.search(r"- 出力した時刻: \d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2} \+00:00", report)
    for section in SECTIONS[1:]:
        body = report.split(f"## {section}\n", 1)[1].split("\n## ", 1)[0]
        assert "なし" in body, section
    assert "|" not in report


async def test_incident_export_sanitizes_external_strings(client):
    incident = await _create(client, title="../etc/passwd\\a\r\nb|`x` <b>")
    iid = UUID(incident["id"])
    async with session_scope() as session:
        session.add_all([
            _event(iid, 0, message=DANGER, entity_name="a|b", event_type="-2+3"),
            _log(iid, 0, host="@host", message=DANGER),
        ])
    path = f"{ROOT}/{incident['id']}/export"
    md = await client.get(path, params={"format": "md"})
    disposition = md.headers["content-disposition"]
    assert re.fullmatch(rf'attachment; filename="incident-\d{{8}}-\d{{6}}-{incident["id"][:8]}\.md"', disposition)
    report = md.text
    assert "- 件名: `` ../etc/passwd\\a  b|`x` <b> ``" in report
    for char in ("\x07", "\u202e", "\r"):
        assert char not in report
    rows = [line for line in report.splitlines() if line.startswith("| 2026")]
    assert len(rows) == 2
    # 表のセルでは | を全角にし、列がずれない（各行のセルの区切りの数が見出しと同じ）。
    headers = [line for line in report.splitlines() if line.startswith("| 時刻")]
    for header, row in zip(headers, rows, strict=True):
        assert row.count("|") == header.count("|")
    assert "`` =cmd｜' /C calc'!A0  <img src=x onerror=alert(1)> `tick` ｜ pipe @octocat #1 ``" in report

    files = _files((await client.get(path, params={"format": "zip"})).content)
    [event] = _rows(files["events.csv"])
    assert (event["message"], event["entity_name"], event["event_type"]) == ("'" + DANGER, "a|b", "'-2+3")
    assert event["notable_score"] == "70"
    [log] = _rows(files["logs.csv"])
    assert (log["host"], log["message"]) == ("'@host", "'" + DANGER)
    assert json.loads(files["incident.json"])["incident"]["title"] == "../etc/passwd\\a\r\nb|`x` <b>"


def _table_rows(report: str, section: str) -> list[str]:
    body = report.split(f"## {section}\n", 1)[1].split("\n## ", 1)[0]
    return [line for line in body.splitlines() if line.startswith("| 2026")]


async def test_incident_export_limits_tables_and_keeps_all_rows_in_csv(client):
    incident = await _create(client)
    iid = UUID(incident["id"])
    async with session_scope() as session:
        session.add_all([_event(iid, index) for index in range(500)])
        session.add_all([_log(iid, index) for index in range(500)])
    path = f"{ROOT}/{incident['id']}/export"
    report = (await client.get(path, params={"format": "md"})).text
    for section in ("紐付けたイベント", "紐付けたログ"):
        rows = _table_rows(report, section)
        assert len(rows) == 100
        assert rows[0].startswith("| 2026/11/01 05:50:00 +00:00 |")
        assert rows[-1].startswith("| 2026/11/01 05:51:39 +00:00 |")
    assert "全 500 件のうち、古い順に 100 件。全件は ZIP の出力にある" in report

    files = _files((await client.get(path, params={"format": "zip"})).content)
    assert "全 500 件のうち、古い順に 100 件。全件は ZIP の events.csv にある" in files["report.md"].decode()
    assert "全 500 件のうち、古い順に 100 件。全件は ZIP の logs.csv にある" in files["report.md"].decode()
    assert len(_rows(files["events.csv"])) == 500
    assert len(_rows(files["logs.csv"])) == 500
    assert len(json.loads(files["incident.json"])["incident"]["events"]) == 500


async def test_incident_export_errors_and_roles(client, viewer_client, anon_client):
    incident = await _create(client)
    path = f"{ROOT}/{incident['id']}/export"
    assert (await anon_client.get(path, params={"format": "md"})).status_code == 401
    assert (await viewer_client.get(path, params={"format": "md"})).status_code == 200
    missing = f"{ROOT}/00000000-0000-0000-0000-000000000000/export"
    assert (await viewer_client.get(missing, params={"format": "md"})).status_code == 404
    assert (await viewer_client.get(f"{ROOT}/bad-id/export", params={"format": "md"})).status_code == 404
    for params in ({}, {"format": "pdf"}, {"format": "md", "time_zone": "Mars/Base"}, {"format": "md", "time_zone": "x" * 129}):
        response = await viewer_client.get(path, params=params)
        assert response.status_code == 422, (params, response.text)
    bad_zone = await viewer_client.get(path, params={"format": "zip", "time_zone": "Mars/Base"})
    assert bad_zone.json()["detail"] == "time_zone に有効な IANA タイムゾーン名を指定してください"


async def test_incident_export_does_not_take_timeline_aggregation_slot(client):
    """タイムラインの自動更新や出力と枠を取り合って 503 にならないよう、集計の枠を使わない。"""
    incident = await _create(client)
    with timeline_aggregation_slot("held-by-another", per_owner_limit=10_000):
        from vcenter_event_assistant.settings_binding import require_settings

        settings = require_settings()
        held = [timeline_aggregation_slot(f"other-{index}") for index in range(settings.context_aggregation_concurrency - 1)]
        for slot in held:
            slot.__enter__()
        try:
            response = await client.get(f"{ROOT}/{incident['id']}/export", params={"format": "zip"})
        finally:
            for slot in reversed(held):
                slot.__exit__(None, None, None)
    assert response.status_code == 200


def test_incident_export_uses_incident_timeline_view_rate_limit() -> None:
    assert _rate_limit_spec("GET", "/api/incidents/abc/export") == ("incident_timeline_view", 60)
    assert _rate_limit_spec("GET", "/api/incidents//export") is None
    assert _rate_limit_spec("POST", "/api/incidents/abc/export") is None


async def test_incident_export_entries_alerts_and_diagnostic_details(client):
    """経過と要約の見えない文字、削除した経過の本文、通知の上限、診断のエラーの区分。"""
    hidden = "前\u202eうしろ\u200b後\u2066隔離\u2069"
    incident = await _create(client, summary=f"要約{hidden}")
    iid = UUID(incident["id"])
    async with session_scope() as session:
        session.add_all([
            IncidentEntry(incident_id=iid, kind="note", body=f"本文{hidden}", author="書いた人", created_at=EDT),
            IncidentEntry(incident_id=iid, kind="note", body="消したはずの本文", author="書いた人", created_at=EST,
                          deleted_by="消した人", deleted_at=EST),
            *[
                IncidentAlert(
                    incident_id=iid, alert_history_id=index + 1, rule_id=3, rule_name="接続の監視",
                    rule_type="event_pattern", alert_level="warning", state="firing",
                    context_key=f"{VC}:host-{index}", occurred_at=EDT + timedelta(seconds=index), vcenter_id=VC,
                    vcenter_name="vc-01", entity_moid=f"host-{index}", entity_name=f"esx-{index}",
                    added_by="紐付けた人", added_at=EST,
                )
                for index in range(150)
            ],
            IncidentDiagnosticRun(
                incident_id=iid, command_kind="builtin", command_ref="esxi.hostname", command_title="ホスト名",
                command_line="hostname", executed=False, params={}, target_id=None, product="esxi",
                host_name="esx-01", ssh_host="10.0.0.99", ssh_port=22, ssh_username="diag-user", status="error",
                exit_status=None, error_code="ssh_auth_failed", stdout="", stderr="", stdout_truncated=False,
                stderr_truncated=False, elapsed_ms=10, started_at=EDT, finished_at=EST, run_by="診断した人",
            ),
        ])
    path = f"{ROOT}/{incident['id']}/export"
    report = (await client.get(path, params={"format": "md"})).text
    for char in ("\u202e", "\u200b", "\u2066", "\u2069"):
        assert char not in report, hex(ord(char))
    assert "```\n要約前うしろ後隔離\n```" in report
    assert "```\n本文前うしろ後隔離\n```" in report
    assert "消したはずの本文" not in report
    assert "（` 消した人 ` が 2026/11/01 06:10:00 +00:00 に削除しました）" in report
    assert len(_table_rows(report, "紐付けた通知")) == 100
    assert "全 150 件のうち、古い順に 100 件。全件は ZIP の出力にある" in report
    assert "| 実行の時刻 | コマンド | ホスト | 結果 | 終了コード | エラーの区分 |" in report
    assert "| 2026/11/01 05:50:00 +00:00 | ` ホスト名 ` | ` esx-01 ` | エラー | - | ` ssh_auth_failed ` |" in report

    files = _files((await client.get(path, params={"format": "zip"})).content)
    assert "全 150 件のうち、古い順に 100 件。全件は ZIP の alerts.csv にある" in files["report.md"].decode()
    alerts = _rows(files["alerts.csv"])
    assert len(alerts) == 150
    assert alerts[-1]["entity_name"] == "esx-149"


async def test_incident_export_names_and_counts_llm_copies(client):
    """生成した文の写しは、メモと分けて名前を出し、分けて数える（Issue #555 の PR F1）。"""
    incident = await _create(client)
    iid = UUID(incident["id"])
    async with session_scope() as session:
        session.add_all([
            IncidentEntry(incident_id=iid, kind="note", body="手で書いたメモ", author="書いた人", created_at=EDT),
            IncidentEntry(incident_id=iid, kind="llm", body="写した文 ```", author="写した人", created_at=EDT),
            IncidentEntry(incident_id=iid, kind="llm", body="", author="写した人", created_at=EST,
                          deleted_by="消した人", deleted_at=EST),
        ])
    path = f"{ROOT}/{incident['id']}/export"
    report = (await client.get(path, params={"format": "md"})).text
    assert "- 経過: 3 件（メモ 1 件、LLM の文の写し 2 件、削除した行 1 件）" in report
    assert "/ メモ / ` 書いた人 `" in report
    assert "/ LLM の文（写し） / ` 写した人 `\n\n````\n写した文 ```\n````" in report
    assert "/ LLM の文（写し） / ` 写した人 `（` 消した人 ` が" in report
    files = _files((await client.get(path, params={"format": "zip"})).content)
    entries = json.loads(files["incident.json"])["incident"]["entries"]
    assert [entry["kind"] for entry in entries] == ["note", "llm", "llm"]


async def test_incident_export_returns_503_while_export_slots_are_full(client):
    """インシデントの出力だけの枠が埋まっていれば、待たずに 503 と Retry-After を返す。"""
    incident = await _create(client)
    path = f"{ROOT}/{incident['id']}/export"
    with ExitStack() as held:
        for _ in range(INCIDENT_EXPORT_CONCURRENCY):
            held.enter_context(incident_export_slot())
        busy = await client.get(path, params={"format": "zip"})
        assert busy.status_code == 503
        assert busy.headers["retry-after"] == "5"
        assert "混み合っています" in busy.json()["detail"]
    assert (await client.get(path, params={"format": "zip"})).status_code == 200


async def test_incident_export_returns_connection_before_generating(client, monkeypatch):
    """生成のあいだ DB の接続を握らない（プールに返してからスレッドで作る）。"""
    incident = await _create(client)
    engine = get_session_factory().kw["bind"].sync_engine
    checked_out = 0
    seen: list[int] = []

    def on_checkout(*_args: object) -> None:
        nonlocal checked_out
        checked_out += 1

    def on_checkin(*_args: object) -> None:
        nonlocal checked_out
        checked_out -= 1

    original = incident_routes.generate_incident_export

    def recording(*args):
        seen.append(checked_out)
        return original(*args)

    monkeypatch.setattr(incident_routes, "generate_incident_export", recording)
    event.listen(engine, "checkout", on_checkout)
    event.listen(engine, "checkin", on_checkin)
    try:
        response = await client.get(f"{ROOT}/{incident['id']}/export", params={"format": "md"})
    finally:
        event.remove(engine, "checkout", on_checkout)
        event.remove(engine, "checkin", on_checkin)
    assert response.status_code == 200
    assert seen == [0]


async def test_incident_export_keeps_slot_until_cancelled_generation_finishes(client, monkeypatch):
    """要求が取り消されても、スレッドの生成が終わるまで枠を返さない。"""
    incident = await _create(client)
    path = f"{ROOT}/{incident['id']}/export"
    started, release = threading.Event(), threading.Event()
    original = incident_routes.generate_incident_export

    def blocking(*args):
        started.set()
        release.wait(10)
        return original(*args)

    monkeypatch.setattr(incident_routes, "generate_incident_export", blocking)
    with ExitStack() as held:
        for _ in range(INCIDENT_EXPORT_CONCURRENCY - 1):
            held.enter_context(incident_export_slot())
        request = asyncio.create_task(client.get(path, params={"format": "md"}))
        assert await asyncio.to_thread(started.wait, 10)
        request.cancel()
        with suppress(asyncio.CancelledError):
            await request
        assert (await client.get(path, params={"format": "md"})).status_code == 503
        release.set()
        for _ in range(100):
            response = await client.get(path, params={"format": "md"})
            if response.status_code != 503:
                break
            await asyncio.sleep(0.05)
        assert response.status_code == 200
