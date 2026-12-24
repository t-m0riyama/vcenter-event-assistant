"""インシデント単位の調査資料を Markdown または ZIP にする（Issue #548）。

形式・無害化・時刻の書き方は、タイムラインの調査資料（案 10）と同じ関数を使う
（``investigation_export_format``）。設計は ``docs/plans/2026-11-25-incident-records.md`` の 11 章。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.datetime_utils import to_utc
from vcenter_event_assistant.api.schemas.diagnostics import DiagnosticRunRead
from vcenter_event_assistant.api.schemas.incidents import (
    AlertLinkRead,
    EventLinkRead,
    IncidentDetail,
    LogLinkRead,
)
from vcenter_event_assistant.services.alert_evidence_report import (
    EvidenceSource,
    evidence_document,
    evidence_lines,
    read_evidence_payload,
    read_evidence_sources,
    read_triggers_without_capture,
    timeline_collected,
    trigger_lines,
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
from vcenter_event_assistant.services.diagnostics.ssh import STDERR_LIMIT, STDOUT_LIMIT
from vcenter_event_assistant.services.log_export import neutralize_csv_formula

# 報告書の表に載せる件数（古い順の先頭）。全件は ZIP の CSV と incident.json に入れる。
TABLE_LIMIT = 100

_STATUS_LABELS = {"open": "対応中", "monitoring": "様子見", "resolved": "解決"}
_LEVEL_LABELS = {"critical": "クリティカル", "error": "エラー", "warning": "警告"}
_ENTRY_KIND_LABELS = {
    "note": "メモ", "llm": "LLM の文（写し）", "change": "項目の変更", "link": "紐付けの変更", "diagnostic": "診断",
}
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
# 選んだときだけ入れる診断の出力（Issue #578）。合計の上限は stdout と stderr の UTF-8 のバイト数で測る。
# 100 件 × 80 KiB で約 7.8 MiB になりうるので、新しい実行から順に、収まるものだけを入れる。
DIAGNOSTIC_OUTPUT_LIMIT = 4 * 1024 * 1024
# 報告書に載せる、1 つの出力の先頭のバイト数。全文は ZIP の diagnostics/ に入れる。
DIAGNOSTIC_MARKDOWN_HEAD = 4 * 1024
# ZIP の evidence/ に入れる発火時の材料（Issue #577 の PR E2）の合計の上限（UTF-8 のバイト数）。1 件は保存の時点で
# 8 MiB までなので、紐付けた行の数だけ大きくなりうる。新しい発火から順に、収まるものだけを入れる。
EVIDENCE_LIMIT = 8 * 1024 * 1024


@dataclass(frozen=True)
class EvidencePlan:
    """ZIP に入れる材料のファイルと、上限のため入れないもの。報告書と incident.json で同じものを使う。

    ``sources`` は材料（``evidence_payload``）を持たない行（材料は ``read_incident_evidence`` が 1 件ずつ読んで、報告書の
    行 ``lines`` と、入れるものだけのファイル ``documents`` にしてから手放す）。``documents`` は入れないものが None。
    ``triggers`` は材料の行の無いスナップショットのアラートの根拠。
    """

    sources: Mapping[UUID, EvidenceSource] = field(default_factory=dict)
    documents: Mapping[UUID, bytes | None] = field(default_factory=dict)
    sizes: Mapping[UUID, int] = field(default_factory=dict)
    lines: Mapping[UUID, tuple[str, ...]] = field(default_factory=dict)
    triggers: Mapping[UUID, dict[str, Any]] = field(default_factory=dict)
    included: frozenset[UUID] = frozenset()
    limit: int = EVIDENCE_LIMIT


async def read_incident_evidence(
    session: AsyncSession, snapshot_ids: Sequence[UUID], zone: ZoneInfo,
) -> EvidencePlan:
    """紐付けたスナップショットの材料を、新しい発火から 1 件ずつ読んで、報告書の行とファイルにする。

    材料は 1 件 8 MiB までありうるので、全件を同時に持たない。大きさは DB では測らない（``_diagnostic_outputs`` と同じ
    理由: 方言ごとにバイト数の取り方が違い、Python で数えた UTF-8 のバイト数とずれる）。報告書には入れないものの節の
    要約も書くので、材料は全件を 1 回ずつ読む。
    """
    sources = await read_evidence_sources(session, snapshot_ids, with_payload=False)
    triggers = await read_triggers_without_capture(session, [sid for sid in snapshot_ids if sid not in sources])
    limit = EVIDENCE_LIMIT
    documents: dict[UUID, bytes | None] = {}
    sizes: dict[UUID, int] = {}
    lines: dict[UUID, tuple[str, ...]] = {}
    included: set[UUID] = set()
    total = 0
    newest = sorted(sources.values(), key=lambda s: (to_utc(s.fired_at), str(s.snapshot_id)), reverse=True)
    for light in newest:
        sid = light.snapshot_id
        source = replace(light, evidence_payload=await read_evidence_payload(session, sid))
        document = json_bytes(evidence_document(source))
        lines[sid] = tuple(evidence_lines(source, zone, document=f"evidence/{sid}.json"))
        size = sizes[sid] = len(document)
        documents[sid] = None
        if total + size <= limit:
            included.add(sid)
            documents[sid] = document
            total += size
    return EvidencePlan(sources, documents, sizes, lines, triggers, frozenset(included), limit)


@dataclass(frozen=True)
class DiagnosticOutput:
    """診断の実行 1 件の出力。詳細の API の型には持たせず、出力を選んだときだけ別に読んで渡す。"""

    stdout: str
    stderr: str


@dataclass(frozen=True)
class _OutputPlan:
    """出力を入れる実行と、上限のため入れない実行。報告書と ZIP で同じものを使う。"""

    outputs: Mapping[int, DiagnosticOutput]
    included: frozenset[int]

    @property
    def omitted(self) -> int:
        return len(self.outputs) - len(self.included)


def _output_size(output: DiagnosticOutput) -> int:
    return len(output.stdout.encode("utf-8")) + len(output.stderr.encode("utf-8"))


def _plan_outputs(runs: Sequence[DiagnosticRunRead], outputs: Mapping[int, DiagnosticOutput]) -> _OutputPlan:
    """新しい実行から順に、合計が上限に収まるものを選ぶ。入らない実行は飛ばし、収まる古い実行は入れる。"""
    remaining = DIAGNOSTIC_OUTPUT_LIMIT
    included: set[int] = set()
    for run in sorted(runs, key=lambda run: (run.started_at, run.id), reverse=True):
        output = outputs.get(run.id)
        if output is None:
            continue
        size = _output_size(output)
        if size <= remaining:
            included.add(run.id)
            remaining -= size
    return _OutputPlan({run.id: outputs[run.id] for run in runs if run.id in outputs}, frozenset(included))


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
    copies = sum(entry.kind == "llm" for entry in incident.entries)
    deleted = sum(entry.deleted_at is not None for entry in incident.entries)
    return [
        f"- 経過: {len(incident.entries)} 件（メモ {notes} 件、LLM の文の写し {copies} 件、削除した行 {deleted} 件）",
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


def _alert_target(alert: AlertLinkRead) -> str:
    """通知の対象。条件のある写し（Issue #576）は「対象 / 条件」で、UUID を含む鍵を出さない。

    ``vcenter_id`` では見分けない（今の種類の写しも、鍵から取り出した値を持つ）。上限で条件が切れないよう、分けて切る。
    """
    if not alert.condition:
        return _cell(alert.entity_name or alert.context_key)
    target = alert.entity_name or alert.entity_moid
    return " / ".join(_cell(part) for part in (target, alert.condition) if part)


def _alerts(incident: IncidentDetail, zone: ZoneInfo, export_format: ExportFormat) -> list[str]:
    def cells(alert: AlertLinkRead) -> list[str]:
        return [
            format_time(alert.occurred_at, zone),
            _cell(alert.rule_name or f"ルール #{alert.rule_id}"),
            _cell(alert.rule_type),
            _cell(alert.alert_level),
            _cell(alert.state),
            _cell(alert.vcenter_name),
            _alert_target(alert),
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


def _snapshots(incident: IncidentDetail, zone: ZoneInfo, evidence: EvidencePlan) -> list[str]:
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
    return lines + _evidence_sections(incident, zone, evidence)


def _evidence_sections(incident: IncidentDetail, zone: ZoneInfo, plan: EvidencePlan) -> list[str]:
    """発火で作った行の、アラートの根拠と発火時の材料（報告書には件数と時刻だけ）。並びは紐付けた順。"""
    if not plan.sources and not plan.triggers:
        return []
    lines: list[str] = []
    if plan.sources:
        lines += [
            "", "発火で作ったスナップショットの材料の全体は、ZIP の出力の evidence/ に 1 件ずつ入れます"
            "（合計の上限まで、新しい発火から順に、収まるものだけ）。",
        ]
    omitted = [s.snapshot_id for s in incident.snapshots if s.snapshot_id in plan.sources and s.snapshot_id not in plan.included]
    if omitted:
        lines.append(
            f"材料のファイルは合計の上限（{plan.limit} バイト）のため、次の {len(omitted)} 件を ZIP に入れていません: "
            + "、".join(code_span(str(sid)) for sid in omitted)
        )
    for snapshot in incident.snapshots:
        trigger = plan.triggers.get(snapshot.snapshot_id)
        if trigger is not None:
            lines.extend((
                "", f"### 発火時の材料（{code_span(str(snapshot.snapshot_id))}）", "",
                "アラートの根拠:", "", *trigger_lines(trigger, zone),
                "", "材料: このスナップショットには材料の行がありません（材料を保存する設定ではなかった発火など）。",
            ))
            continue
        source = plan.sources.get(snapshot.snapshot_id)
        if source is None:
            continue
        lines.extend((
            "", f"### 発火時の材料（{code_span(str(snapshot.snapshot_id))}）", "",
            "アラートの根拠:", "", *trigger_lines(source.trigger_evidence, zone),
            "", "材料:", "", *plan.lines[source.snapshot_id],
        ))
        if timeline_collected(source) and source.has_result:
            lines.append("- タイムラインは、このスナップショットの調査資料の出力で出せます。")
    return lines


def _output_lines(
    run: DiagnosticRunRead,
    stream: str,
    text: str,
    saved_truncated: bool,
    saved_limit: int,
    export_format: ExportFormat,
) -> list[str]:
    label = "標準出力" if stream == "stdout" else "標準エラー"
    data = text.encode("utf-8")
    lines = [f"{label}（{len(data)} バイト）", ""]
    if not data:
        # 0 件を「何も無かった」と読ませない。記録された量だけを書く。
        return [*lines, "記録された出力は 0 バイトです。", ""]
    head = data[:DIAGNOSTIC_MARKDOWN_HEAD].decode("utf-8", "ignore")
    lines.extend((note_block(head), ""))
    if len(data) > DIAGNOSTIC_MARKDOWN_HEAD:
        where = "ZIP の" if export_format == "zip" else "ZIP で出力したときの"
        what = "保存した分" if saved_truncated else "全文"
        lines.extend((f"先頭 4 KiB。{what}は {where} diagnostics/{run.id}-{stream}.txt にあります。", ""))
    if saved_truncated:
        lines.extend((
            # 上限は受け取ったバイト数に当てる。読めない UTF-8 の置き換えで、保存した文字列は少し超えうる。
            f"保存のときに、受け取った出力の先頭 {saved_limit // 1024} KiB だけを残したため、"
            "それより後の出力は残っていません。", "",
        ))
    return lines


def _diagnostic_outputs(
    incident: IncidentDetail, zone: ZoneInfo, export_format: ExportFormat, plan: _OutputPlan,
) -> list[str]:
    lines: list[str] = []
    for run in incident.diagnostic_runs:
        output = plan.outputs.get(run.id)
        if output is None:
            continue
        lines.extend((
            "",
            f"### 実行 ID {run.id}: {format_time(run.started_at, zone)} {_cell(run.command_title)}"
            f"（{_cell(run.host_name)}）",
            "",
        ))
        if run.id not in plan.included:
            lines.extend(("出力の合計の上限のため、この実行の出力は入れていません。画面の診断の結果で確かめてください。", ""))
            continue
        if run.executed is False:
            lines.extend(("コマンドを実行する前に終わりました。", ""))
        lines.extend(_output_lines(run, "stdout", output.stdout, run.stdout_truncated, STDOUT_LIMIT, export_format))
        lines.extend(_output_lines(run, "stderr", output.stderr, run.stderr_truncated, STDERR_LIMIT, export_format))
    return lines


def _diagnostics(
    incident: IncidentDetail, zone: ZoneInfo, export_format: ExportFormat, plan: _OutputPlan | None,
) -> list[str]:
    if not incident.diagnostic_runs:
        return ["なし"]
    if plan is None:
        lines = ["コマンドの出力、コマンドライン、接続先は入れていません。画面の診断の結果で確かめてください。"]
    else:
        lines = [
            "コマンドライン、接続先は入れていません。",
            "出力は、1 件ごとに標準出力と標準エラーの先頭 4 KiB までです。"
            + ("全文は ZIP の diagnostics/ にあります。" if export_format == "zip" else "全文は ZIP の出力に入れます。"),
        ]
        if plan.omitted:
            lines.append(
                f"出力の合計の上限（4 MiB）のため、{plan.omitted} 件の実行の出力を入れていません。"
                "新しい実行から順に、収まるものを入れています。"
            )
    lines.extend((
        "",
        "| 実行の時刻 | コマンド | ホスト | 結果 | 終了コード | エラーの区分 |",
        "| --- | --- | --- | --- | --- | --- |",
    ))
    # エラーの区分（error_code）は、結果がエラーの行で理由を読めるように出す。
    lines.extend(
        f"| {format_time(run.started_at, zone)} | {_cell(run.command_title)} | {_cell(run.host_name)} | "
        f"{_RUN_STATUS_LABELS[run.status]} | {'-' if run.exit_status is None else run.exit_status} | "
        f"{_cell(run.error_code)} |"
        for run in incident.diagnostic_runs
    )
    if plan is not None:
        lines.extend(_diagnostic_outputs(incident, zone, export_format, plan))
    return lines


def _report(
    incident: IncidentDetail,
    export_format: ExportFormat,
    zone: ZoneInfo,
    exported_at: datetime,
    plan: _OutputPlan | None,
    evidence: EvidencePlan,
) -> str:
    summary = note_block(incident.summary) if incident.summary.strip() else "なし"
    header = _header(incident, zone, exported_at)
    if plan is not None and plan.included:
        header.append("診断の出力（IP・WWN・利用者名を含むことがあります）が入っています。")
    elif plan is not None:
        # 含める指定でも、入れた出力が無いことを書く。「異常なし」とは読ませない。
        header.append(
            "診断の出力を含める指定で出力しましたが、入れた出力はありません（理由は「診断の実行」の節にあります）。"
            if incident.diagnostic_runs
            else "診断の出力を含める指定で出力しましたが、診断の実行が無いため、入れた出力はありません。"
        )
    lines = [
        *header,
        "", "## 概要", "", *_overview(incident),
        "", "## 要約", "", summary,
        "", "## 経過", "", *_entries(incident, zone),
        "", "## 紐付けたイベント", "", *_events(incident, zone, export_format),
        "", "## 紐付けた通知", "", *_alerts(incident, zone, export_format),
        "", "## 紐付けたログ", "", *_logs(incident, zone, export_format),
        "", "## 紐付けたスナップショット", "", *_snapshots(incident, zone, evidence),
        "", "## 診断の実行", "", *_diagnostics(incident, zone, export_format, plan),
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
# 対象を列に持つ通知の写し（Issue #576）が 1 件でもあるときだけ、``entity_name`` の後に足す列。
_ALERT_CONDITION_COLUMNS = ("condition", "stage")
_LOG_COLUMNS = (
    "effective_at", "occurred_at", "collected_at", "id", "log_id", "vcenter_id", "vcenter_name", "collector_id",
    "source_id", "log_kind", "file_generation", "byte_offset", "host", "severity", "message", "message_truncated",
    "source_exists", "added_by", "added_at",
)


def _alert_columns(alerts: Sequence[AlertLinkRead]) -> tuple[str, ...]:
    if not any(alert.condition or alert.stage for alert in alerts):
        return _ALERT_COLUMNS
    at = _ALERT_COLUMNS.index("entity_name") + 1
    return _ALERT_COLUMNS[:at] + _ALERT_CONDITION_COLUMNS + _ALERT_COLUMNS[at:]


def _incident_json(
    incident: IncidentDetail, zone: ZoneInfo, exported_at: datetime, plan: _OutputPlan | None,
    evidence: EvidencePlan,
) -> bytes:
    data = incident.model_dump(mode="json", exclude={"diagnostic_runs"})
    data["diagnostic_runs"] = [
        run.model_dump(mode="json", include=set(DIAGNOSTIC_RUN_FIELDS)) for run in incident.diagnostic_runs
    ]
    document: dict[str, Any] = {
        "exported_at": to_utc(exported_at).isoformat().replace("+00:00", "Z"),
        "time_zone": zone.key,
        "incident": data,
    }
    if plan is not None:
        # 出力の本文は diagnostics/ のファイルに置き、ここには入れたかどうかと大きさだけを書く。
        document["diagnostic_output"] = {
            "limit_bytes": DIAGNOSTIC_OUTPUT_LIMIT,
            "runs": [
                {
                    "id": run.id,
                    "included": run.id in plan.included,
                    "stdout_bytes": len(plan.outputs[run.id].stdout.encode("utf-8")),
                    "stderr_bytes": len(plan.outputs[run.id].stderr.encode("utf-8")),
                    "stdout_truncated": run.stdout_truncated,
                    "stderr_truncated": run.stderr_truncated,
                }
                for run in incident.diagnostic_runs
                if run.id in plan.outputs
            ],
        }
    if evidence.sources:
        # 材料の本文は evidence/ のファイルに置き、ここには入れたかどうかと大きさだけを書く。
        document["alert_evidence"] = {
            "limit_bytes": evidence.limit,
            # 紐付けた順（報告書と同じ）。
            "snapshots": [
                {
                    "snapshot_id": str(sid),
                    "capture_status": evidence.sources[sid].capture_status,
                    "included": sid in evidence.included,
                    "bytes": evidence.sizes[sid],
                }
                for sid in (snapshot.snapshot_id for snapshot in incident.snapshots)
                if sid in evidence.sources
            ],
        }
    return json_bytes(document)


def _diagnostic_files(incident: IncidentDetail, plan: _OutputPlan | None) -> list[tuple[str, bytes]]:
    """入れる実行の出力を、全文（保存の上限まで）のファイルにする。0 バイトの出力はファイルを作らない。"""
    if plan is None:
        return []
    files: list[tuple[str, bytes]] = []
    for run in incident.diagnostic_runs:
        if run.id not in plan.included:
            continue
        output = plan.outputs[run.id]
        for stream, text in (("stdout", output.stdout), ("stderr", output.stderr)):
            if text:
                files.append((f"diagnostics/{run.id}-{stream}.txt", text.encode("utf-8")))
    return files


def _document(plan: EvidencePlan, snapshot_id: UUID) -> bytes:
    document = plan.documents[snapshot_id]
    if document is None:
        raise ValueError("入れないと決めた材料のファイルを書こうとしました")
    return document


def generate_incident_export(
    incident: IncidentDetail,
    export_format: ExportFormat,
    zone: ZoneInfo,
    exported_at: datetime,
    diagnostic_outputs: Mapping[int, DiagnosticOutput] | None = None,
    alert_evidence: EvidencePlan | None = None,
) -> tuple[str, bytes]:
    """インシデントの詳細から、添付ファイルの名前と中身を作る。ファイル名は ASCII だけ（件名は使わない）。

    ``diagnostic_outputs`` は、診断の出力を入れると選んだときだけ渡す（実行の ID ごと）。None なら入れない。
    ``alert_evidence`` は、紐付けたスナップショットの発火時の材料（``read_incident_evidence``。Issue #577）。
    """
    local = to_utc(exported_at).astimezone(zone)
    filename = f"incident-{local:%Y%m%d-%H%M%S}-{str(incident.id)[:8]}"
    plan = None if diagnostic_outputs is None else _plan_outputs(incident.diagnostic_runs, diagnostic_outputs)
    evidence = alert_evidence or EvidencePlan()
    report = _report(incident, export_format, zone, exported_at, plan, evidence).encode("utf-8")
    if export_format == "md":
        return f"{filename}.md", report
    files = (
        ("report.md", report),
        ("incident.json", _incident_json(incident, zone, exported_at, plan, evidence)),
        ("events.csv", _links_csv(incident.events, _EVENT_COLUMNS, frozenset({"occurred_at", "added_at"}), zone)),
        ("alerts.csv", _links_csv(
            incident.alerts, _alert_columns(incident.alerts), frozenset({"occurred_at", "added_at"}), zone,
        )),
        (
            "logs.csv",
            _links_csv(
                incident.logs, _LOG_COLUMNS,
                frozenset({"effective_at", "occurred_at", "collected_at", "added_at"}), zone,
            ),
        ),
        *_diagnostic_files(incident, plan),
        *(
            (f"evidence/{snapshot.snapshot_id}.json", _document(evidence, snapshot.snapshot_id))
            for snapshot in incident.snapshots
            if snapshot.snapshot_id in evidence.included
        ),
    )
    return f"{filename}.zip", zip_bytes(files, local)
