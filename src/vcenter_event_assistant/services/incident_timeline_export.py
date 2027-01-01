"""タイムラインの調査資料を Markdown または ZIP にする。"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from typing import Any
from dataclasses import dataclass
from datetime import datetime
from itertools import chain
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import JsonValue

from vcenter_event_assistant.api.datetime_utils import to_utc
from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    BaselineBand,
    IncidentTimelineDetectedPattern,
    IncidentTimelineDetectedPatternDetectionRow,
    IncidentTimelineDetectedPatternGroup,
    IncidentTimelineDetectedPatternGroupRow,
    IncidentTimelineSavedViewRequest,
    IncidentTimelineViewItem,
    IncidentTimelineViewRequest,
    IncidentTimelineViewResponse,
    TimelineSource,
)
from vcenter_event_assistant.rules.config_changes import CONFIG_CHANGE_LABELS
from vcenter_event_assistant.services.alert_evidence_report import (
    EvidenceSource,
    evidence_document,
    evidence_lines,
    trigger_lines,
)
from vcenter_event_assistant.services.incident_timeline_view import (
    OVERVIEW_FIELDS,
    select_without_anchor,
)
# 無害化と書式はインシデントの出力と共有する。このモジュールの中では元の短い名前で使う。
from vcenter_event_assistant.services.investigation_export_format import (
    CELL_LIMIT as _CELL_LIMIT,
    ExportFormat,
    ExportResultTooLarge,
    code_span as _code,
    csv_bytes as _csv,
    csv_time as _csv_time,
    format_time as _time,
    json_bytes as _json,
    note_block as _note,
    zip_bytes,
)
from vcenter_event_assistant.services.log_export import neutralize_csv_formula
from vcenter_event_assistant.services.timeline_context import fit_timeline_context
from vcenter_event_assistant.services.log_patterns.severity import severity_name

ViewRequest = IncidentTimelineViewRequest | IncidentTimelineSavedViewRequest

DETAIL_MAX_CHARS = 2000
RESULT_MAX_BYTES = 8 * 1024 * 1024
_DETAIL_CUT_MARK = "…（出力時に切り詰めました）"
_CONDITIONS_UNREADABLE = "保存した条件を読めません"
_NOTABLE_LIMIT = 100
_SOURCES: dict[TimelineSource, str] = {
    "event": "イベント",
    "alert": "アラート",
    "metric": "メトリクス",
    "log": "ログ",
}
_OMITTED_SOURCE_REASONS = {"too_many_rows": "行数が上限を超えた"}
_ITEM_COLUMNS = (
    "timestamp",
    "timestamp_utc_offset",
    "kind_label",
    "level",
    "vcenter_name",
    "entity_name",
    "title",
    "detail",
    "count",
    "score",
    "id",
    "kind",
    "entity_type",
    "vcenter_id",
    "entity_moid",
    "end",
    "end_utc_offset",
    "event_id",
    "event_type",
    "alert_history_id",
    "alert_rule_id",
    "alert_rule_name",
    "alert_rule_type",
    "alert_state",
    "metric_key",
    "log_id",
    "threshold_pct",
    "peak_value",
    "peak_at",
    "peak_at_utc_offset",
    "sample_count",
    "continues_from_before",
    "continues_after",
    "time_zone",
    "config_change_kind",
    "entity_match",
)
_TEXT_COLUMNS = frozenset(
    (
        "title",
        "detail",
        "entity_name",
        "entity_type",
        "vcenter_name",
        "event_type",
        "alert_rule_name",
        "alert_rule_type",
        "alert_state",
        "metric_key",
        "entity_moid",
        "config_change_kind",
    )
)


@dataclass(frozen=True)
class SavedSnapshotSource:
    """保存時点の出典と、報告書に添えるメモ。"""

    id: UUID
    saved_at: datetime
    operator_note: str
    # 自動のスナップショット（発火で作った行）のアラートの根拠と、発火時の材料の行（Issue #577 の PR E2）。
    trigger_evidence: dict[str, Any] | None = None
    evidence: EvidenceSource | None = None


def _vcenter_name(
    result: IncidentTimelineViewResponse, vcenter_id: UUID, current_name: str | None
) -> str:
    candidates = chain(
        result.items,
        result.highlights.top_entities,
        result.highlights.detected_patterns,
    )
    return next(
        (
            item.vcenter_name
            for item in candidates
            if item.vcenter_id == vcenter_id and item.vcenter_name
        ),
        current_name or str(vcenter_id),
    )


def _conditions(
    result: IncidentTimelineViewResponse,
    request: ViewRequest | None,
    zone: ZoneInfo,
    current_vcenter_name: str | None,
) -> list[str]:
    # 対応を使ったときだけ書く。対応の無い環境の報告書は変えない（Issue #569）。
    log_scope = (
        ["- ログの絞り込み: ログのホストの対応（対応の無いホストは、名前の完全一致）"] if result.log_scope == "linked" else []
    )
    if request is None:
        return [
            f"- 期間: {_time(result.from_utc, zone)} ～ {_time(result.to_utc, zone)}",
            *log_scope,
            f"- その他の条件: {_CONDITIONS_UNREADABLE}",
        ]
    vcenter = (
        _code(_vcenter_name(result, request.vcenter_id, current_vcenter_name))
        if request.vcenter_id is not None
        else "すべて"
    )
    sources = "、".join(_code(source) for source in request.sources or ()) or "-"
    entity_label = (
        "対象（部分一致）"
        if request.entity_moid is None
        else "対象（moid の無いイベント・ログの完全一致）"
    )
    return [
        f"- 期間: {_time(request.from_time, zone)} ～ {_time(request.to_time, zone)}",
        f"- 起点: {_time(request.anchor_time, zone)}",
        f"- vCenter: {vcenter}",
        f"- {entity_label}: {_code(request.entity)}",
        f"- {_moid_label(result, request)}: {_code(request.entity_moid)}",
        *log_scope,
        f"- 種別: {sources}",
        f"- min_score: {_number(request.min_score)}",
        f"- メトリクスのしきい値: CPU {_percent(request.metric_threshold_cpu_pct)}、"
        f"メモリ {_percent(request.metric_threshold_memory_pct)}",
    ]


def _moid_label(result: IncidentTimelineViewResponse, request: ViewRequest) -> str:
    """「対象の moid」の欄の名前。関連する対象（子表）を含めた結果かを、イベントの行の entity_match で見分ける。

    vCenter と moid で絞った新しい結果では、イベントの行はすべて primary か related を持つ。Issue #572 より前に
    保存した結果の行にはキーが無く（None）、主な対象だけで絞っている。イベントの行が無ければどちらとも
    決められないので、元の名前のままにする。
    """
    if request.entity_moid is None or request.vcenter_id is None:
        return "対象の moid"
    events = [item for item in result.items if item.kind == "event"]
    if not events:
        return "対象の moid"
    if any(item.entity_match is not None for item in events):
        return "対象の moid（関連する対象を含む）"
    return "対象の moid（主な対象だけ。関連する対象を含める前に保存した結果）"


def _number(value: int | float | None) -> str:
    return "-" if value is None else str(value)


def _percent(value: float | None) -> str:
    return "-" if value is None else f"{value:g}%"


def _overview(result: IncidentTimelineViewResponse) -> list[str]:
    omitted = "、".join(
        f"{_SOURCES[item.source]}（{_OMITTED_SOURCE_REASONS[item.reason]}）"
        for item in result.omitted_sources
    )
    counts = Counter(item.kind for item in result.items)
    count_label = "（表示した範囲の件数）" if result.truncated or result.config_change_items_truncated else ""
    added_count = result.config_change_items_shown
    shown = len(result.items) - added_count
    lines = [
        f"- 出来事: {shown} 件 / 総数 {result.total_items} 件",
        f"- 打ち切り: {'あり' if result.truncated else 'なし'}",
        f"- 省いた種別: {omitted or '-'}",
        f"- 種類ごとの件数{count_label}: "
        + "、".join(
            f"{label} {counts[source]} 件" for source, label in _SOURCES.items()
        ),
    ]
    if added_count:
        lines.append(f"- 追加した構成変更の行: {added_count} 件")
    if result.config_change_items_truncated:
        lines.append(
            f"- 構成変更の行は起点（または期間の終わり）に近い {added_count} 件だけを一覧に表示"
        )
    return lines


def _highlights(result: IncidentTimelineViewResponse, zone: ZoneInfo) -> list[str]:
    highlights = result.highlights
    signal = highlights.first_signal
    lines = ["### 最初の兆候", ""]
    if signal is None:
        lines.append("なし")
    else:
        entity = _code(signal.entity_name or signal.ref.entity_moid)
        if signal.entity_match == "related":
            # 重要な出来事の表と同じく、関連する対象として入っているイベントに印を付ける
            entity = f"{entity}（関連）"
        lines.append(
            f"- {_time(signal.timestamp_utc, zone)} / {_SOURCES[signal.kind]} / {signal.level} / "
            f"{entity} / {_code(signal.title)} / {_code(signal.detail)}"
        )
    lines.extend(("", "### 影響の大きい対象（上位）", ""))
    lines.extend(
        [
            f"- {_code(entity.entity_name)} / {_code(entity.vcenter_name)} / "
            f"{entity.item_count} 件 / {_time(entity.first_seen_utc, zone)}"
            for entity in highlights.top_entities
        ]
        or ["なし"]
    )
    lines.extend(("", "### 初めて出た種別", ""))
    lines.extend(
        [
            f"- {_code(event.event_type)} / {event.count} 件 / {_time(event.first_seen_utc, zone)}"
            f" / 最大スコア {event.max_score}"
            for event in highlights.new_event_types
        ]
        or ["なし"]
    )
    lines.extend(("", "### 初めて警告以上で出たログの型", ""))
    lines.extend(_new_log_patterns_highlight(result, zone))
    lines.extend(("", "### 検知した障害パターン", ""))
    lines.extend(_detected_patterns_highlight(result, zone))
    omitted = "、".join(_code(pattern) for pattern in highlights.omitted_patterns)
    lines.append(f"- 判定を省いたパターン: {omitted or '-'}")
    lines.extend(("", "### 構成変更", ""))
    lines.extend(_config_changes_highlight(result, zone))
    lines.extend(("", "### 平常との比較", ""))
    lines.extend(_baseline_highlight(result, zone))
    return lines


# まとまりの下に並べるホストの数（Issue #573 の PR D）。インシデントへの追加と同じ 20 台。
_GROUP_HOSTS_LIMIT = 20


def _pattern_parts(pattern: IncidentTimelineDetectedPattern, zone: ZoneInfo) -> list[str]:
    """検知 1 件の、対象・デバイス・期間・件数の欄。"""
    parts = [_code(pattern.entity_name or pattern.entity_moid)]
    if pattern.subject == "device":
        if pattern.device_id:
            parts.append(_code(pattern.device_id))
        elif pattern.event_ids:
            parts.append(f"デバイスを特定できません（イベント ID {pattern.event_ids[0]}）")
        else:
            parts.append("デバイスを特定できません")
    parts.extend((f"{_time(pattern.first_utc, zone)} ～ {_time(pattern.last_utc, zone)}", f"{pattern.event_count} 件"))
    return parts


def _group_scope_label(group: IncidentTimelineDetectedPatternGroup) -> str:
    scope = group.scope
    if scope.kind == "device":
        target = f"デバイス {_code(scope.device_id or '不明')}"
    else:
        target = f"クラスタ {_code(scope.name or scope.moid or '不明')}"
    return f"{target} のホスト {group.host_count} 台"


def _group_hosts(group: IncidentTimelineDetectedPatternGroup) -> list[IncidentTimelineDetectedPattern]:
    """ホストごとに最初のメンバー（表示の順）。同じホストの 2 件目以降の検知は数えない。"""
    seen: set[str] = set()
    hosts = []
    for member in group.members:
        if member.entity_moid not in seen:
            seen.add(member.entity_moid)
            hosts.append(member)
    return hosts


def _detected_patterns_highlight(result: IncidentTimelineViewResponse, zone: ZoneInfo) -> list[str]:
    """検知した障害パターン。まとまり（Issue #573）は 1 行にし、その下にホストを 20 台まで並べる。

    行の項目の無い保存済みの結果（``detected_pattern_rows`` が None）は、今までどおり検知を 1 件ずつ書く。
    """
    highlights = result.highlights
    lines: list[str] = []
    rows = highlights.detected_pattern_rows
    if rows is None:
        for pattern in highlights.detected_patterns:
            lines.append("- " + " / ".join([_code(pattern.title), *_pattern_parts(pattern, zone), _code(pattern.description)]))
        shown, total, unit = len(highlights.detected_patterns), highlights.detected_patterns_total, ""
    else:
        for row in rows:
            if isinstance(row, IncidentTimelineDetectedPatternDetectionRow):
                pattern = row.detection
                lines.append("- " + " / ".join([_code(pattern.title), *_pattern_parts(pattern, zone), _code(pattern.description)]))
                continue
            group = row.group
            lines.append("- " + " / ".join((
                _code(group.title), _group_scope_label(group), _code(group.vcenter_name or str(group.vcenter_id)),
                f"{_time(group.first_utc, zone)} ～ {_time(group.last_utc, zone)}", f"{group.event_count} 件",
                _code(group.description),
            )))
            hosts = _group_hosts(group)[:_GROUP_HOSTS_LIMIT]
            lines.extend("  - " + " / ".join(_pattern_parts(member, zone)) for member in hosts)
            if group.host_count > len(hosts):
                lines.append(f"  - ほか {group.host_count - len(hosts)} 台")
        shown, total = len(rows), highlights.detected_pattern_rows_total or len(rows)
        # 単位は、まとまりが 1 つでもあるときだけ添える（単独の検知だけなら数え方は今までと変わらない）。
        grouped = any(not isinstance(row, IncidentTimelineDetectedPatternDetectionRow) for row in rows)
        unit = "（まとまりは 1 件と数える）" if grouped else ""
    if shown == 0:
        lines.append("判定の無い結果と、判定して 0 件だった結果は見分けられません。")
        lines.append("")
    if total > shown:
        lines.append(f"- 総数: {total} 件{unit}")
    return lines


def _new_log_patterns_highlight(result: IncidentTimelineViewResponse, zone: ZoneInfo) -> list[str]:
    highlights = result.highlights
    if highlights.log_patterns_backfill_pending:
        return ["台帳の埋め戻し中のため、判定していません。"]
    patterns = highlights.new_log_patterns
    if patterns is None:
        return ["判定していません（この機能の前に保存した結果、または種別にログが無い）"]

    lines = [
        f"- {_time(pattern.first_utc, zone)} / {_code(pattern.template)} / {_code(pattern.log_kind)}"
        f" / {_code(pattern.vcenter_name)} / {'、'.join(_code(host) for host in pattern.hosts)}"
        f" / {pattern.count} 件 / 最大重大度 {severity_name(pattern.max_severity_rank)}"
        for pattern in patterns
    ] or ["なし"]
    if highlights.new_log_patterns_total > len(patterns):
        lines.append(f"- 総数 {highlights.new_log_patterns_total} 件")
    warmups = highlights.log_patterns_warming_up
    if warmups:
        lines.extend(("", "慣らしの期間にあるため判定から除いた出どころ（最大 20 件）"))
        for source in warmups:
            end = _time(source.warmup_ends_at, zone) if source.warmup_ends_at else "開始時刻の記録なし"
            lines.append(
                f"- {_code(source.vcenter_name)} / {_code(source.host or source.source_id)}"
                f" / {_code(source.log_kind)} / {end}"
            )
        remaining = highlights.log_patterns_warming_up_total - len(warmups)
        if remaining > 0:
            lines.append(f"- ほかに {remaining} 件")
    if highlights.new_log_patterns_out_of_retention:
        lines.extend(("", "ログの保持期間で行が削除された型は、一覧に出ないことがあります。"))
    return lines


def _config_diff_value(value: JsonValue) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _config_changes_highlight(result: IncidentTimelineViewResponse, zone: ZoneInfo) -> list[str]:
    highlights = result.highlights
    changes = highlights.config_changes
    if changes is None:
        return ["判定していません（この機能の前に保存した結果、または種別にイベントが無い）"]

    lines = []
    for change in changes:
        time = _time(change.first_utc, zone)
        if change.first_utc != change.last_utc:
            time += f" ～ {_time(change.last_utc, zone)}"
        users = "、".join(_code(name) for name in change.user_names) or "-"
        lines.append(
            f"- {time} / {_code(change.label)} / {_code(change.entity_name or change.entity_moid)}"
            f" / {_code(change.vcenter_name)} / {users} / {change.event_count} 件"
        )
        diffs = change.diffs or []
        first_success = change.diffs_first_success_at
        for diff in diffs:
            target = (diff.entity_name or diff.entity_moid) if change.diffs_multiple_targets else None
            label = " / ".join(
                _code(part)
                for part in (target, diff.category_label, diff.element_label, diff.attribute_label)
                if part
            )
            old = _code(_config_diff_value(diff.old_value))
            new = _code(_config_diff_value(diff.new_value))
            if diff.attribute is None:
                change_text = f"追加 {new}" if diff.old_value is None else f"削除 {old}"
            else:
                change_text = f"{old} → {new}"
            reset_note = ""
            if first_success is not None and to_utc(diff.observed_at) < to_utc(first_success):
                reset_note = " 記録をやり直す前の値"
            lines.append(
                f"  - {label}: {change_text}"
                f"（{_time(diff.changed_after, zone)} から {_time(diff.observed_at, zone)} の間）{reset_note}"
            )
        if change.diffs_total > len(diffs):
            lines.append(f"  - ほか {change.diffs_total - len(diffs)} 件")
    if not changes:
        lines.append("なし")
    counts = "、".join(
        f"{_code(CONFIG_CHANGE_LABELS.get(kind, kind))} {count} 件"
        for kind, count in highlights.config_change_counts.items()
    )
    lines.extend((
        "",
        f"- 種類ごとの件数: {counts or '-'}",
        f"- 表示の上限を超えた件数: {max(0, highlights.config_changes_total - len(changes))} 件",
        f"- 読み込み上限による打ち切り: {'あり' if highlights.config_changes_truncated else 'なし'}",
    ))
    return lines


_BASELINE_UNJUDGED = {
    "disabled": "平常との比較は無効です（BASELINE_ENABLED=false）",
    "warming_up": "比べられる過去の週が足りないため判定していません（ならし中）",
    "window_too_long": "期間が 7 日を超えるため判定していません",
    "out_of_range": "比べる過去が集計の保持期間より古いため判定していません",
}


def _compact(value: float) -> str:
    """整数は小数点なし、それ以外は小数 1 桁までで表す。"""
    rounded = round(value, 1)
    return str(int(rounded)) if rounded == int(rounded) else f"{rounded:.1f}"


def _band_text(band: BaselineBand, unit: str = "") -> str:
    return (
        f"平常 {_compact(band.low)}〜{_compact(band.high)}{unit}"
        f"（中央値 {_compact(band.median)}、{band.weeks} 週）"
    )


def _baseline_block(
    title: str, items: list[str] | None, total: int
) -> list[str]:
    lines = ["", title]
    if items is None:
        lines.append("判定していません（種別が選ばれていない）")
        return lines
    lines.extend(items or ["なし"])
    if total > len(items):
        lines.append(f"- 総数 {total} 件")
    return lines


def _baseline_highlight(result: IncidentTimelineViewResponse, zone: ZoneInfo) -> list[str]:
    highlights = result.highlights
    status = highlights.baseline_status
    if status is None:
        return ["判定していません（この機能の前に保存した結果）"]
    if status != "ok":
        return [_BASELINE_UNJUDGED[status]]

    def when(hour: datetime | None) -> str:
        return _time(hour, zone) if hour is not None else "期間全体"

    events = highlights.unusual_event_types
    metrics = highlights.unusual_metrics
    logs = highlights.unusual_log_hosts
    lines = [f"- 平常の範囲: 直近 {highlights.baseline_weeks} 週の同じ曜日・同じ時間帯"]
    lines.extend(_baseline_block(
        "平常より多いイベント種別（vCenter 全体）",
        None if events is None else [
            f"- {when(e.hour_start_utc)} / {_code(e.event_type)} / {_code(e.vcenter_name)}"
            f" / {e.count} 件 / {_band_text(e.band, ' 件')}"
            for e in events
        ],
        highlights.unusual_event_types_total,
    ))
    if highlights.unusual_metrics_omitted:
        lines.extend(("", "平常から外れたメトリクス",
                      "系列が多すぎるため判定を省きました（BASELINE_METRIC_KEYS で対象を絞れます）"))
    else:
        lines.extend(_baseline_block(
            "平常から外れたメトリクス",
            None if metrics is None else [
                f"- {when(m.hour_start_utc)} / {_code(m.entity_name or m.entity_moid)}"
                f" / {_code(m.metric_key)} / {_code(m.vcenter_name)}"
                f" / {_compact(m.value)}（平常より{'多い' if m.direction == 'high' else '少ない'}）"
                f" / {_band_text(m.band)}"
                for m in metrics
            ],
            highlights.unusual_metrics_total,
        ))
    lines.extend(_baseline_block(
        "エラーログが平常より多いホスト",
        None if logs is None else [
            f"- {when(h.hour_start_utc)} / {_code(h.host)} / {_code(h.vcenter_name)}"
            f" / {h.error_count} 件 / {_band_text(h.band, ' 件')}"
            for h in logs
        ],
        highlights.unusual_log_hosts_total,
    ))
    return lines


def _notable_items(
    items: list[IncidentTimelineViewItem],
) -> list[IncidentTimelineViewItem]:
    warnings: list[int] = []
    info: list[int] = []
    for index, item in enumerate(items):
        (info if item.level == "info" else warnings).append(index)

    chosen: list[int] = []
    for group in (warnings, info):
        remaining = _NOTABLE_LIMIT - len(chosen)
        if remaining == 0:
            break
        selected = select_without_anchor([items[index] for index in group], remaining)
        chosen.extend(group[index] for index in selected)
    return [items[index] for index in sorted(chosen)]


def _notable_table(
    result: IncidentTimelineViewResponse, zone: ZoneInfo, export_format: ExportFormat
) -> list[str]:
    items = _notable_items(result.items)
    count = len(result.items)
    if result.truncated:
        added_count = result.config_change_items_shown
        displayed = f"表示した {count - added_count} 件"
        if added_count:
            displayed += f"と構成変更の追加 {added_count} 件"
        included = (
            "を ZIP の items.csv に入れた"
            if export_format == "zip"
            else "は ZIP の出力にある"
        )
        summary = (
            f"総数 {result.total_items} 件のうち、{displayed}{included}。"
            f"報告書の表はそのうち {len(items)} 件"
        )
    else:
        included = (
            "ZIP の items.csv にある" if export_format == "zip" else "ZIP の出力にある"
        )
        if result.config_change_items_truncated:
            summary = f"一覧の {count} 件のうち {len(items)} 件。一覧に表示した行は {included}"
        else:
            summary = f"全 {count} 件のうち {len(items)} 件。全件は {included}"
    if result.config_change_items_truncated:
        summary += "。打ち切った構成変更の行は CSV に含まれません"
    rows = [
        summary,
        "",
        "| 時刻 | 種類 | レベル | vCenter | 対象 | 表題 | 詳細 | 件数 | スコア |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in items:
        vcenter, entity, title, detail = (
            _code(value, limit=_CELL_LIMIT, cell=True)
            for value in (
                item.vcenter_name,
                item.entity_name or item.ref.entity_moid,
                item.title,
                item.detail,
            )
        )
        if item.entity_match == "related":
            # 絞り込んだ対象が、主な対象ではなく関連する対象として入っているイベント
            entity = f"{entity}（関連）"
        rows.append(
            f"| {_time(item.timestamp_utc, zone)} | {_SOURCES[item.kind]} | {item.level} | "
            f"{vcenter} | {entity} | {title} | {detail} | {item.count} | {_number(item.score)} |"
        )
    return rows


def _report(
    result: IncidentTimelineViewResponse,
    request: ViewRequest | None,
    export_format: ExportFormat,
    zone: ZoneInfo,
    exported_at: datetime,
    aggregated_at: datetime | None,
    snapshot: SavedSnapshotSource | None,
    current_vcenter_name: str | None,
) -> str:
    period = f"{_time(result.from_utc, zone)} ～ {_time(result.to_utc, zone)}"
    lines = [
        f"# インシデントタイムライン 調査資料（{period}）",
        "",
        f"- 出力した時刻: {_time(exported_at, zone)}",
    ]
    if snapshot is None:
        lines.extend(
            (
                f"- 出典: 今の表示（集計した時刻: {_time(aggregated_at, zone)}）",
                "- 表示の後に集計し直したので、画面と件数が違うことがある",
            )
        )
    else:
        lines.append(
            f"- 出典: 保存した結果（ID: {_code(str(snapshot.id))}、保存の時刻: {_time(snapshot.saved_at, zone)}）"
        )
    lines.extend(("", "上限付きの要約です。サポートバンドルの代わりにはなりません。"))
    lines.extend(
        ("", "## 条件", "", *_conditions(result, request, zone, current_vcenter_name))
    )
    if snapshot is not None and snapshot.trigger_evidence is not None:
        lines.extend(("", "## アラートの根拠", "", *trigger_lines(snapshot.trigger_evidence, zone)))
    if snapshot is not None and snapshot.evidence is not None:
        lines.extend(("", "## 発火時の材料", "", *evidence_lines(snapshot.evidence, zone)))
        lines.append("- 材料の全体は、ZIP の出力の evidence.json に入れます（報告書には件数と時刻だけを書きます）。")
    if snapshot is not None:
        lines.extend(("", "## メモ", "", _note(snapshot.operator_note)))
    lines.extend(("", "## 概要", "", *_overview(result)))
    lines.extend(("", "## ハイライト", "", *_highlights(result, zone)))
    lines.extend(_context_sections(result, request, zone, export_format, saved=snapshot is not None))
    lines.extend(
        ("", "## 注目すべき出来事", "", *_notable_table(result, zone, export_format))
    )
    return "\n".join(lines) + "\n"


# 足した 3 つの節（Issue #578）。表は 20 行まで（インシデントの出力の TABLE_LIMIT と同じ書き方）。
_CONTEXT_ROWS = 20
_RELATIONS = {"cluster": "クラスタ", "hosts": "ホスト", "vms": "VM", "datastores": "データストア", "networks": "ネットワーク"}
_IMPACT_STATUS = {
    "ok": "記録あり",
    "stale": "前後の観測の間（その間の変化は反映していない）",
    "absent_at_time": "この時点の観測では対象が見えていない",
    "not_recorded": "この時点の関係は記録されていない",
    "unknown_target": "この対象の関係の記録が無い",
    "unsupported_type": "この種類の対象の影響範囲は出せない",
}
_ALARM_STATES = {"open": "発生中", "open_unknown": "発生中（観測が最新でない）", "cleared": "解消", "unknown": "不明"}


def _rows_note(total: int, saved: int, shown: int, export_format: ExportFormat) -> list[str]:
    if total <= shown:
        return []
    where = "result.json" if export_format == "zip" else "ZIP の result.json"
    note = f"全 {total} 件のうち {shown} 件。" + (f"全件は {where}" if saved >= total else f"保存した {saved} 件は {where}")
    return ["", note]


_OBSERVATION = {
    "ready": "観測中",
    "stale": "最新の観測が古い",
    "failed": "取得に失敗している",
    "pending": "まだ観測していない",
    "disabled": "観測していない（無効）",
}
# 0 件や空の節を「なし」とだけ書かない（集めていない・観測していない場合と区別できないため）。
_NO_RECORD = "記録がありません（集めていない場合を含みます）"
# 原因の候補の VM は、値が 0 の記録を数えない（``services/top_vms.py``）。0 の記録はあるかもしれない。
_NO_POSITIVE_RECORD = "0 より大きい値の記録がありません（集めていない場合を含みます）"


def _missing_section(
    result: IncidentTimelineViewResponse, name: str, request: ViewRequest | None, *, saved: bool
) -> str | None:
    """節が無い理由のうち、3 つの節に共通のもの。入っていれば None、節ごとの理由が要るなら空の文字列。"""
    if getattr(result, name) is not None:
        return None
    if result.omitted_sections is None:
        # 保存した結果では、この機能の前の保存と、外した名前さえ入らなかった保存を区別できない。
        # 今の表示の出力は必ず集めるので、無い理由は大きさの上限だけ。
        return "この機能の前の保存、または大きさの上限のため入れていません" if saved else "大きさの上限のため入れていません"
    if name in result.omitted_sections:
        return "大きさの上限のため入れていません"
    if request is not None and request.entity_moid is None:
        # entity_moid は vcenter_id と組でしか指定できない（要求の検証）
        return "対象を vCenter と moid で絞っていないため入れていません"
    return ""


def _impact_section(
    result: IncidentTimelineViewResponse,
    request: ViewRequest | None,
    zone: ZoneInfo,
    export_format: ExportFormat,
    *,
    saved: bool,
) -> list[str]:
    missing = _missing_section(result, "impact", request, saved=saved)
    impact = result.impact
    if missing is not None or impact is None:
        if missing:
            return [missing]
        if request is None:
            return ["入れていません（保存した条件を読めないため、理由は分かりません）"]
        return ["入れていません（登録されていない vCenter）"]
    target = impact.target
    lines = [
        f"- 対象: {_code(target.name)} / {_code(target.entity_type)} / {_code(target.moid)}",
        f"- 時点: {_time(impact.at, zone)} / 記録の状態: {_IMPACT_STATUS[impact.status]}",
    ]
    if impact.changes is not None:
        total = impact.changes.total
        lines.append(f"- 期間中の関係の変化: {f'{total} 件' if total else '記録された変化はありません'}")
    for group in impact.groups:
        shown = group.items[:_CONTEXT_ROWS]
        lines.extend(("", f"### {_RELATIONS[group.relation]}（{group.total} 件）", ""))
        lines.extend(
            f"- {_code(item.name)} / {_code(item.moid)}" + ("（この時点では外れている）" if item.removed else "")
            for item in shown
        )
        if not shown:
            lines.append("記録された関係はありません")
        lines.extend(_rows_note(group.total, len(group.items), len(shown), export_format))
    return lines


def _top_vms_section(
    result: IncidentTimelineViewResponse, request: ViewRequest | None, zone: ZoneInfo, *, saved: bool
) -> list[str]:
    missing = _missing_section(result, "top_vms", request, saved=saved)
    top_vms = result.top_vms
    if missing is not None or top_vms is None:
        if missing:
            return [missing]
        # 種類は影響範囲の対象からしか分からない（在庫に無い moid・登録されていない vCenter・影響範囲を外した結果）。
        entity_type = result.impact.target.entity_type if result.impact is not None else None
        if entity_type is not None and entity_type != "HostSystem":
            return ["対象がホストではないため入れていません"]
        return ["対象の種類が分からないため入れていません"]
    lines = [
        f"- ホストの最大値: {_code(peak.metric_key)} {_compact(peak.peak_value)}（{_time(peak.peak_at_utc, zone)}）"
        for peak in top_vms.host_peaks
    ] or [f"- ホストの最大値: {_NO_RECORD}"]
    if not top_vms.metrics:
        lines.append(f"- VM の指標: {_NO_POSITIVE_RECORD}")
    for metric in top_vms.metrics:
        lines.extend(("", f"### {_code(metric.metric_key)}", ""))
        lines.extend(
            f"- {_code(vm.name or vm.vm_moid)} / 最大 {_compact(vm.peak_value)}（{_time(vm.peak_at_utc, zone)}）"
            for vm in metric.vms
        )
        if not metric.vms:
            lines.append(_NO_POSITIVE_RECORD)
    return lines


def _alarm_scope_note(request: ViewRequest | None) -> str:
    """アラームの区間は vCenter と moid の組でしか対象を絞れない（画面のアラームの行の注記と同じ）。"""
    if request is None:
        return ""
    note = ""
    if request.entity is not None and request.entity_moid is None:
        note = "アラームは対象では絞っていません（vCenter と moid の指定が必要です）。"
    if request.vcenter_id is None:
        note += "すべての vCenter の区間です。"
    return note


def _alarm_section(
    result: IncidentTimelineViewResponse,
    request: ViewRequest | None,
    zone: ZoneInfo,
    export_format: ExportFormat,
    *,
    saved: bool,
) -> list[str]:
    missing = _missing_section(result, "alarm_intervals", request, saved=saved)
    alarms = result.alarm_intervals
    if missing is not None or alarms is None:
        return [missing or "入れていません"]
    when = "保存の時点" if saved else "出力の時点"
    note = _alarm_scope_note(request)
    lines = [note, ""] if note else []
    observed = "、".join(
        f"{_code(item.vcenter_name)} は{_OBSERVATION[item.status]}" for item in alarms.observations
    ) or "観測する vCenter がありません"
    unobserved = not alarms.observations or any(item.status != "ready" for item in alarms.observations)
    if not alarms.items:
        lines.append(f"記録された区間はありません（アラームの観測（{when}）: {observed}）")
        if unobserved:
            lines.append("観測していないため、アラームが無かったとは言えません。")
        return lines
    if unobserved:
        lines.extend((f"アラームの観測（{when}）: {observed}。観測していない間の区間は入っていません。", ""))
    shown = alarms.items[:_CONTEXT_ROWS]
    lines.extend((
        f"| 重大度 | アラーム | 対象 | vCenter | 発生 | 最後に確認 | 解消 | 状態（{when}） |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ))
    for item in shown:
        name, entity, vcenter = (
            _code(value, limit=_CELL_LIMIT, cell=True) for value in (item.alarm_name, item.entity_name, item.vcenter_name)
        )
        ended = _time(item.ended_at, zone) if item.ended_at is not None else "-"
        lines.append(
            f"| {'重大' if item.max_severity == 'red' else '警告'} | {name} | {entity} | {vcenter} | "
            f"{_time(item.triggered_at, zone)} | {_time(item.last_seen_at, zone)} | {ended} | {_ALARM_STATES[item.state]} |"
        )
    return lines + _rows_note(alarms.total, len(alarms.items), len(shown), export_format)


def _context_sections(
    result: IncidentTimelineViewResponse,
    request: ViewRequest | None,
    zone: ZoneInfo,
    export_format: ExportFormat,
    *,
    saved: bool,
) -> list[str]:
    return [
        "", "## 影響範囲", "", *_impact_section(result, request, zone, export_format, saved=saved),
        "", "## 原因の候補の VM", "", *_top_vms_section(result, request, zone, saved=saved),
        "", "## 期間のアラーム", "", *_alarm_section(result, request, zone, export_format, saved=saved),
    ]


def _items_csv(result: IncidentTimelineViewResponse, zone: ZoneInfo) -> bytes:
    def rows() -> Iterable[dict[str, object]]:
        for item in result.items:
            fields = item.model_dump(exclude={"ref", "timestamp_utc", "end_utc"})
            fields["kind_label"] = _SOURCES[item.kind]
            # 共通の対象の鍵（Issue #573 の PR F）の scope_kind・scope_value は列に足さない（今の列を変えない）。
            # 対象は detail の「対象: クラスタ cl01」に出る。
            # ログの行の log_host・log_kind・log_link_unused（Issue #569）も同じ。題の「ホストの表記 種類」に出る。
            fields.update(item.ref.model_dump(
                exclude={"peak_at_utc", "scope_kind", "scope_value", "log_host", "log_kind", "log_link_unused"},
            ))
            for key, value in (
                ("timestamp", item.timestamp_utc),
                ("end", item.end_utc),
                ("peak_at", item.ref.peak_at_utc),
            ):
                fields[key], fields[f"{key}_utc_offset"] = _csv_time(value, zone)
            for key in _TEXT_COLUMNS:
                if isinstance(fields[key], str):
                    fields[key] = neutralize_csv_formula(fields[key])
            fields["time_zone"] = zone.key
            yield fields

    return _csv(_ITEM_COLUMNS, rows())


def _overview_csv(result: IncidentTimelineViewResponse, zone: ZoneInfo) -> bytes:
    def rows() -> Iterable[dict[str, object]]:
        for bucket in result.overview:
            start, offset = _csv_time(bucket.bucket_start_utc, zone)
            yield {
                **bucket.model_dump(exclude={"bucket_start_utc"}),
                "bucket_start": start,
                "bucket_start_utc_offset": offset,
                "time_zone": zone.key,
            }

    return _csv(
        ("bucket_start", "bucket_start_utc_offset", *OVERVIEW_FIELDS, "time_zone"),
        rows(),
    )


def _with_cut_details(
    result: IncidentTimelineViewResponse,
) -> IncidentTimelineViewResponse:
    def cut(item: IncidentTimelineViewItem) -> IncidentTimelineViewItem:
        if item.detail is None or len(item.detail) <= DETAIL_MAX_CHARS:
            return item
        return item.model_copy(
            update={"detail": item.detail[:DETAIL_MAX_CHARS] + _DETAIL_CUT_MARK}
        )

    highlights = result.highlights
    if highlights.first_signal is not None:
        highlights = highlights.model_copy(
            update={"first_signal": cut(highlights.first_signal)}
        )
    return result.model_copy(
        update={"items": [cut(item) for item in result.items], "highlights": highlights}
    )


def _without_device_datastores(result: IncidentTimelineViewResponse) -> IncidentTimelineViewResponse:
    """デバイスのまとまりに添えたデータストア（PR G）を外す。画面にだけ出し、調査資料には入れない（計画書 6 章）。"""
    rows = result.highlights.detected_pattern_rows
    if rows is None or not any(
        isinstance(row, IncidentTimelineDetectedPatternGroupRow) and row.group.device_datastores is not None
        for row in rows
    ):
        return result
    kept = [
        row.model_copy(update={"group": row.group.model_copy(update={"device_datastores": None})})
        if isinstance(row, IncidentTimelineDetectedPatternGroupRow) else row
        for row in rows
    ]
    return result.model_copy(
        update={"highlights": result.highlights.model_copy(update={"detected_pattern_rows": kept})}
    )


def _conditions_json(
    result: IncidentTimelineViewResponse,
    request: ViewRequest | None,
    zone: ZoneInfo,
    exported_at: datetime,
    aggregated_at: datetime | None,
    snapshot: SavedSnapshotSource | None,
) -> bytes:
    view_request = (
        request.model_dump(mode="json", by_alias=True)
        if request is not None
        else {
            "from": to_utc(result.from_utc).isoformat().replace("+00:00", "Z"),
            "to": to_utc(result.to_utc).isoformat().replace("+00:00", "Z"),
            "detail": _CONDITIONS_UNREADABLE,
        }
    )
    data = {
        "view_request": view_request,
        "source": "snapshot" if snapshot is not None else "current",
        "exported_at": exported_at.isoformat(),
        "time_zone": zone.key,
    }
    if snapshot is not None:
        data.update(
            snapshot_id=str(snapshot.id),
            saved_at=to_utc(snapshot.saved_at).isoformat(),
            operator_note=snapshot.operator_note,
        )
    elif aggregated_at is not None:
        data["aggregated_at"] = aggregated_at.isoformat()
    return _json(data)


def generate_investigation_export(
    result: IncidentTimelineViewResponse,
    request: ViewRequest | None,
    export_format: ExportFormat,
    zone: ZoneInfo,
    exported_at: datetime,
    *,
    snapshot: SavedSnapshotSource | None = None,
    aggregated_at: datetime | None = None,
    current_vcenter_name: str | None = None,
) -> tuple[str, bytes]:
    """出典と結果から、添付ファイルの名前と中身を作る。"""
    local = to_utc(exported_at).astimezone(zone)
    filename = f"timeline-{local:%Y%m%d-%H%M%S}"
    if snapshot is not None:
        filename += f"-{str(snapshot.id)[:8]}"
    else:
        result = _with_cut_details(result)
    result = _without_device_datastores(result)

    if export_format == "zip":
        measured: list[tuple[IncidentTimelineViewResponse, bytes]] = []
        if snapshot is None:
            # 足す前の結果で超えるなら今と同じく 413。収まるなら、上限に収まる節だけを足す（Issue #578、計画書 5.3）。
            # 収まった形を測ったバイト列を、そのまま result.json にする（測り直さない）。
            def fits(candidate: IncidentTimelineViewResponse) -> bool:
                raw = _json(candidate.model_dump(mode="json"))
                if len(raw) > RESULT_MAX_BYTES:
                    return False
                measured[:] = [(candidate, raw)]
                return True

            fitted = fit_timeline_context(result, fits)
            if fitted is None:
                raise ExportResultTooLarge
            result = fitted
        result_json = (
            measured[0][1] if measured and measured[0][0] is result else _json(result.model_dump(mode="json"))
        )

    report = _report(
        result,
        request,
        export_format,
        zone,
        exported_at,
        aggregated_at,
        snapshot,
        current_vcenter_name,
    ).encode("utf-8")
    if export_format == "md":
        return f"{filename}.md", report

    files: tuple[tuple[str, bytes], ...] = (
        ("report.md", report),
        ("items.csv", _items_csv(result, zone)),
        ("overview.csv", _overview_csv(result, zone)),
        ("result.json", result_json),
        (
            "conditions.json",
            _conditions_json(
                result, request, zone, exported_at, aggregated_at, snapshot
            ),
        ),
    )
    if snapshot is not None and snapshot.evidence is not None:
        files += (("evidence.json", _json(evidence_document(snapshot.evidence))),)
    return f"{filename}.zip", zip_bytes(files, local)
