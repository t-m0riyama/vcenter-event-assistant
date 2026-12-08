"""インシデント単位の調査資料を Markdown または ZIP にする（Issue #548）。

形式・無害化・時刻の書き方は、タイムラインの調査資料（案 10）と同じ関数を使う
（``investigation_export_format``）。設計は ``docs/plans/2026-11-25-incident-records.md`` の 11 章。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from vcenter_event_assistant.api.datetime_utils import to_utc
from vcenter_event_assistant.api.schemas.incidents import (
    AlertLinkRead,
    EventLinkRead,
    IncidentDetail,
    LogLinkRead,
)
from vcenter_event_assistant.services.investigation_export_format import (
    CELL_LIMIT,
    ExportFormat,
    code_span,
    csv_bytes,
    csv_time,
    format_time,
    json_bytes,
    note_block,
    zip_bytes,
)
from vcenter_event_assistant.services.log_export import neutralize_csv_formula

# 報告書の表に載せる件数（古い順の先頭）。全件は ZIP の CSV と incident.json に入れる。
TABLE_LIMIT = 100

_STATUS_LABELS = {"open": "対応中", "monitoring": "様子見", "resolved": "解決"}
_LEVEL_LABELS = {"critical": "クリティカル", "error": "エラー", "warning": "警告"}
_ENTRY_KIND_LABELS = {"note": "メモ", "change": "項目の変更", "link": "紐付けの変更", "diagnostic": "診断"}
_RUN_STATUS_LABELS = {"succeeded": "成功", "failed": "失敗", "error": "エラー"}
# 診断の実行で資料に入れる列。出力（stdout・stderr）、コマンドライン、引数、接続先（SSH のホスト・ポート・
# ユーザー名）は入れない（案 9 の計画書 10 章。出力には IP アドレスや WWN が入り、匿名化で伏せられない）。
DIAGNOSTIC_RUN_FIELDS = (
    "id",
    "command_ref",
    "command_title",
    "product",
    "host_name",
    "status",
    "exit_status",
    "error_code",
    "started_at",
    "finished_at",
    "run_by",
)


def _cell(value: str | None) -> str:
    return code_span(value, limit=CELL_LIMIT, cell=True)


def _source(exists: bool) -> str:
    return "あり" if exists else "削除済み"


def _header(incident: IncidentDetail, zone: ZoneInfo, exported_at: datetime) -> list[str]:
    def by(at: datetime, name: str) -> str:
        return f"{format_time(at, zone)}（{code_span(name)}）"

    return [
        "# インシデント 調査資料",
        "",
        f"- 件名: {code_span(incident.title)}",
        f"- ID: {code_span(str(incident.id))}",
        f"- 状態: {_STATUS_LABELS[incident.status]}",
        f"- 重大度: {_LEVEL_LABELS[incident.level] if incident.level else '-'}",
        f"- 担当: {code_span(incident.assignee)}",
        f"- 開始の時刻: {format_time(incident.started_at, zone)}",
        f"- 作成: {by(incident.created_at, incident.created_by)}",
        f"- 最終更新: {by(incident.updated_at, incident.updated_by)}",
        f"- 解決の時刻: {format_time(incident.resolved_at, zone)}",
        f"- 出力した時刻: {format_time(exported_at, zone)}",
        "",
        "上限付きの要約です。サポートバンドルの代わりにはなりません。",
        "名前やイベント・ログの本文が入っています。外部に渡すときは、中身を確かめてください。",
    ]


def _overview(incident: IncidentDetail) -> list[str]:
    notes = sum(entry.kind == "note" for entry in incident.entries)
    deleted = sum(entry.deleted_at is not None for entry in incident.entries)
    return [
        f"- 経過: {len(incident.entries)} 件（メモ {notes} 件、削除した行 {deleted} 件）",
        f"- 紐付けたイベント: {len(incident.events)} 件",
        f"- 紐付けた通知: {len(incident.alerts)} 件",
        f"- 紐付けたログ: {len(incident.logs)} 件",
        f"- 紐付けたスナップショット: {len(incident.snapshots)} 件",
        f"- 診断の実行: {len(incident.diagnostic_runs)} 件",
    ]


def _entries(incident: IncidentDetail, zone: ZoneInfo) -> list[str]:
    lines: list[str] = []
    for entry in incident.entries:
        head = f"- {format_time(entry.created_at, zone)} / {_ENTRY_KIND_LABELS[entry.kind]} / {code_span(entry.author)}"
        if entry.deleted_at is not None:
            lines.extend((
                f"{head}（{code_span(entry.deleted_by)} が {format_time(entry.deleted_at, zone)} に削除しました）",
                "",
            ))
            continue
        # 自動の記録にも変更前の件名などの外から来た文字列が入るので、種類を問わずコードブロックに入れる。
        lines.extend((head, "", note_block(entry.body), ""))
    return lines or ["なし"]


def _table[T](
    rows: Sequence[T],
    columns: Sequence[str],
    cells: Callable[[T], Sequence[str]],
    csv_name: str,
    export_format: ExportFormat,
) -> list[str]:
    if not rows:
        return ["なし"]
    if len(rows) <= TABLE_LIMIT:
        summary = f"全 {len(rows)} 件（古い順）"
    else:
        where = f"ZIP の {csv_name} にある" if export_format == "zip" else "ZIP の出力にある"
        summary = f"全 {len(rows)} 件のうち、古い順に {TABLE_LIMIT} 件。全件は {where}"
    lines = [
        summary,
        "",
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    lines.extend("| " + " | ".join(cells(row)) + " |" for row in rows[:TABLE_LIMIT])
    return lines


def _events(incident: IncidentDetail, zone: ZoneInfo, export_format: ExportFormat) -> list[str]:
    def cells(event: EventLinkRead) -> list[str]:
        return [
            format_time(event.occurred_at, zone),
            _cell(event.severity),
            str(event.notable_score),
            _cell(event.vcenter_name),
            _cell(event.entity_name or event.entity_moid),
            _cell(event.event_type),
            _cell(event.user_name),
            _cell(event.message),
            _cell(event.user_comment),
            _source(event.source_exists),
        ]

    columns = ("時刻", "重大度", "スコア", "vCenter", "対象", "種別", "利用者", "本文", "運用メモ", "元の行")
    return _table(incident.events, columns, cells, "events.csv", export_format)


def _alerts(incident: IncidentDetail, zone: ZoneInfo, export_format: ExportFormat) -> list[str]:
    def cells(alert: AlertLinkRead) -> list[str]:
        return [
            format_time(alert.occurred_at, zone),
            _cell(alert.rule_name or f"ルール #{alert.rule_id}"),
            _cell(alert.rule_type),
            _cell(alert.alert_level),
            _cell(alert.state),
            _cell(alert.vcenter_name),
            _cell(alert.entity_name or alert.context_key),
            _source(alert.source_exists),
        ]

    columns = ("時刻", "ルール", "ルールの種類", "レベル", "状態", "vCenter", "対象", "元の行")
    return _table(incident.alerts, columns, cells, "alerts.csv", export_format)


def _logs(incident: IncidentDetail, zone: ZoneInfo, export_format: ExportFormat) -> list[str]:
    def cells(log: LogLinkRead) -> list[str]:
        return [
            format_time(log.effective_at, zone),
            _cell(log.host),
            _cell(log.vcenter_name),
            _cell(log.log_kind),
            _cell(log.severity),
            _cell(log.message),
            "保存時に切り詰め" if log.message_truncated else "-",
            _source(log.source_exists),
        ]

    columns = ("時刻", "ホスト", "vCenter", "ログの種類", "重大度", "本文", "本文の切り詰め", "元の行")
    lines = _table(incident.logs, columns, cells, "logs.csv", export_format)
    if incident.logs:
        lines[1:1] = [
            "",
            "時刻は、ログの並びと期間に使う時刻（ログに書かれた時刻が無ければ取り込みの時刻）。"
            "本文は紐付けたときに 2,000 文字まで写した。",
        ]
    return lines


def _snapshots(incident: IncidentDetail, zone: ZoneInfo) -> list[str]:
    if not incident.snapshots:
        return ["なし"]
    lines = [
        "スナップショットの結果は入れていません。結果は、タイムラインのスナップショットの調査資料の出力で出せます。",
        "",
        "| ID | 期間 | 保存の時刻 | 結果 | メモ |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines.extend(
        f"| {code_span(str(snapshot.snapshot_id))} | {format_time(snapshot.from_time, zone)} ～ "
        f"{format_time(snapshot.to_time, zone)} | {format_time(snapshot.created_at, zone)} | "
        f"{'結果あり' if snapshot.has_result else '結果なし'} | {_cell(snapshot.operator_note)} |"
        for snapshot in incident.snapshots
    )
    return lines


def _diagnostics(incident: IncidentDetail, zone: ZoneInfo) -> list[str]:
    if not incident.diagnostic_runs:
        return ["なし"]
    lines = [
        "コマンドの出力、コマンドライン、接続先は入れていません。画面の診断の結果で確かめてください。",
        "",
        "| 実行の時刻 | コマンド | ホスト | 結果 | 終了コード | エラーの区分 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    # エラーの区分（error_code）は、結果がエラーの行で理由を読めるように出す。
    lines.extend(
        f"| {format_time(run.started_at, zone)} | {_cell(run.command_title)} | {_cell(run.host_name)} | "
        f"{_RUN_STATUS_LABELS[run.status]} | {'-' if run.exit_status is None else run.exit_status} | "
        f"{_cell(run.error_code)} |"
        for run in incident.diagnostic_runs
    )
    return lines


def _report(incident: IncidentDetail, export_format: ExportFormat, zone: ZoneInfo, exported_at: datetime) -> str:
    summary = note_block(incident.summary) if incident.summary.strip() else "なし"
    lines = [
        *_header(incident, zone, exported_at),
        "", "## 概要", "", *_overview(incident),
        "", "## 要約", "", summary,
        "", "## 経過", "", *_entries(incident, zone),
        "", "## 紐付けたイベント", "", *_events(incident, zone, export_format),
        "", "## 紐付けた通知", "", *_alerts(incident, zone, export_format),
        "", "## 紐付けたログ", "", *_logs(incident, zone, export_format),
        "", "## 紐付けたスナップショット", "", *_snapshots(incident, zone),
        "", "## 診断の実行", "", *_diagnostics(incident, zone),
    ]
    return "\n".join(lines).rstrip("\n") + "\n"


def _links_csv(
    rows: Iterable[BaseModel],
    columns: tuple[str, ...],
    time_columns: frozenset[str],
    zone: ZoneInfo,
) -> bytes:
    """写しの行を CSV にする。時刻の列ごとに ``<列名>_utc_offset`` を持ち、文字列の列に数式の無害化を当てる。"""
    header = tuple(
        name for column in columns
        for name in ((column, f"{column}_utc_offset") if column in time_columns else (column,))
    ) + ("time_zone",)

    def lines() -> Iterable[dict[str, object]]:
        for row in rows:
            fields: dict[str, object] = {"time_zone": zone.key}
            for column in columns:
                value: Any = getattr(row, column)
                if column in time_columns:
                    fields[column], fields[f"{column}_utc_offset"] = csv_time(value, zone)
                elif isinstance(value, bool):
                    fields[column] = "true" if value else "false"
                elif isinstance(value, str):
                    fields[column] = neutralize_csv_formula(value)
                else:
                    fields[column] = "" if value is None else str(value)
            yield fields

    return csv_bytes(header, lines())


_EVENT_COLUMNS = (
    "occurred_at", "id", "event_id", "vcenter_id", "vcenter_name", "collector_id", "vmware_key", "event_type",
    "severity", "notable_score", "entity_type", "entity_name", "entity_moid", "user_name", "message",
    "user_comment", "source_exists", "added_by", "added_at",
)
_ALERT_COLUMNS = (
    "occurred_at", "id", "alert_history_id", "rule_id", "rule_name", "rule_type", "alert_level", "state",
    "context_key", "vcenter_id", "vcenter_name", "entity_moid", "entity_name", "source_exists", "added_by",
    "added_at",
)
_LOG_COLUMNS = (
    "effective_at", "occurred_at", "collected_at", "id", "log_id", "vcenter_id", "vcenter_name", "collector_id",
    "source_id", "log_kind", "file_generation", "byte_offset", "host", "severity", "message", "message_truncated",
    "source_exists", "added_by", "added_at",
)


def _incident_json(incident: IncidentDetail, zone: ZoneInfo, exported_at: datetime) -> bytes:
    data = incident.model_dump(mode="json", exclude={"diagnostic_runs"})
    data["diagnostic_runs"] = [
        run.model_dump(mode="json", include=set(DIAGNOSTIC_RUN_FIELDS)) for run in incident.diagnostic_runs
    ]
    return json_bytes({
        "exported_at": to_utc(exported_at).isoformat().replace("+00:00", "Z"),
        "time_zone": zone.key,
        "incident": data,
    })


def generate_incident_export(
    incident: IncidentDetail,
    export_format: ExportFormat,
    zone: ZoneInfo,
    exported_at: datetime,
) -> tuple[str, bytes]:
    """インシデントの詳細から、添付ファイルの名前と中身を作る。ファイル名は ASCII だけ（件名は使わない）。"""
    local = to_utc(exported_at).astimezone(zone)
    filename = f"incident-{local:%Y%m%d-%H%M%S}-{str(incident.id)[:8]}"
    report = _report(incident, export_format, zone, exported_at).encode("utf-8")
    if export_format == "md":
        return f"{filename}.md", report
    files = (
        ("report.md", report),
        ("incident.json", _incident_json(incident, zone, exported_at)),
        ("events.csv", _links_csv(incident.events, _EVENT_COLUMNS, frozenset({"occurred_at", "added_at"}), zone)),
        ("alerts.csv", _links_csv(incident.alerts, _ALERT_COLUMNS, frozenset({"occurred_at", "added_at"}), zone)),
        (
            "logs.csv",
            _links_csv(
                incident.logs, _LOG_COLUMNS,
                frozenset({"effective_at", "occurred_at", "collected_at", "added_at"}), zone,
            ),
        ),
    )
    return f"{filename}.zip", zip_bytes(files, local)
